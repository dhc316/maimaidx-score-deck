"""Integration contracts for the adapted backend; all databases are temporary."""
import copy,hashlib,json,socket,sqlite3,sys,tempfile,unittest,uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from archive_service import ArchiveService,MODELS,User,UserMusic,UserItem,LocalTicket,LocalOperation,PendingAction,db
from local_archive_backend.local_actions import LocalActionError

CATALOG=[dict(music_id=8,movie_id=8,title='合成测试曲',artist='Synthetic',levels=[dict(level=2,maxNotes=35)]),dict(music_id=10009,movie_id=9,title='Synthetic DX',levels=[dict(level=3,maxNotes=40)])]


def fixture():
    datasets={}
    for key,model in MODELS.items():
        row={'userId':12345678}
        for c in model.__table__.columns:
            if c.name in ('id','userId','updateTime') or c.nullable:continue
            row[c.name]=False if c.type.python_type is bool else 0
        datasets[key]=[row]
    datasets['profile'][0].update(username='合成玩家',playerRating=12345,playCount=20)
    datasets['music'][0].update(musicId=8,level=2,playCount=2,achievement=1005000,deluxscoreMax=99,comboStatus=2,syncStatus=0,scoreRank=13)
    datasets['items'][0].update(itemKind=1,itemId=25,stock=1,isValid=True)
    datasets['maps'][0].update(mapId=10,distance=75,isClear=True,isComplete=False,isLock=False)
    datasets['characters'][0].update(characterId=30,level=12,awakening=1,useCount=2)
    datasets['courses'][0].update(courseId=40,bestAchievement=1000000,bestDeluxscore=99,playCount=1)
    datasets['login-bonuses'][0].update(bonusId=50,point=3,isCurrent=True,isComplete=False)
    return dict(format='ScoreDesk.archive-snapshot/1',sourceUserId=12345678,name='合成快照',datasets=datasets,local={})


class Archives(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.service=ArchiveService(self.root/'archive.db',CATALOG)
        self.p=self.service.create_profile('本地档案');self.pid=self.p['id'];self.services=[]
    def tearDown(self):
        for s in self.services:s.close()
        self.service.close();self.temp.cleanup()
    def snapshot(self,name='snapshot.json',payload=None):
        path=self.root/name;path.write_text(json.dumps(payload or fixture(),ensure_ascii=False),encoding='utf8');return path
    def imported(self):return self.service.import_snapshot(self.snapshot())['id']
    def grant(self,**kw):return self.service.perform(self.pid,'grant_ticket',dict(ticketId=5,quantity=3,validDays=7,**kw))

    def test_fresh_database_has_no_demo_player(self):
        other=ArchiveService(self.root/'empty.db',CATALOG);self.services.append(other);self.assertEqual(other.profiles(),[])
    def test_new_local_archive_has_no_fake_scores(self):
        self.assertEqual(self.service.overview(self.pid)['counts']['music'],0);self.assertIsNone(self.service.overview(self.pid)['rating'])
    def test_profile_rename_does_not_change_game_username(self):
        self.service.rename(self.pid,'新的档案名');self.assertEqual(self.service.profiles()[0]['alias'],'新的档案名');self.assertEqual(self.service.records(self.pid,'profile')['record']['username'],'本地档案')
    def test_profile_id_validation(self):
        for value in (True,None,'1',99999):
            with self.assertRaises(ValueError):self.service.overview(value)
    def test_name_validation(self):
        for value in ('',' '*4,'x'*41):
            with self.assertRaises(ValueError):self.service.create_profile(value)
    def test_import_discards_card_and_cabinet_credentials(self):
        data=fixture();data['datasets']['profile'][0].update(accessCode='synthetic-secret',lastClientId='private-device')
        pid=self.service.import_snapshot(self.snapshot(payload=data))['id']
        with self.service.context():
            user=db.session.get(User,-pid);self.assertIsNone(user.accessCode);self.assertIsNone(user.lastClientId)
    def test_ticket_catalog_and_removed_ids(self):
        ids = [row['id'] for row in self.service.state(self.pid)['ticketTypes']]
        self.assertEqual(ids, [2,3,5,10005,10105,10205,11001,30001,30002,30003])
        for tid in (4, 6):
            with self.assertRaisesRegex(LocalActionError, '不支持该票券'):
                self.service.perform(self.pid, 'grant_ticket', dict(ticketId=tid))
        for tid in ids:
            self.service.perform(self.pid, 'grant_ticket', dict(ticketId=tid))
        self.assertEqual(self.service.state(self.pid)['tickets']['activeStock'], 10)

    def test_grant_mile_and_replay(self):
        self.assertEqual(self.service.state(self.pid)['mileStock'], 0)
        op = str(uuid.uuid4())
        first = self.service.perform(self.pid, 'grant_mile', dict(amount=23), op)
        self.assertEqual((first['amount'], first['beforeStock'], first['afterStock']), (23, 0, 23))
        self.assertFalse(first['replayed'])
        replay = self.service.perform(self.pid, 'grant_mile', dict(amount=23), op)
        self.assertEqual(replay, dict(first, replayed=True))
        self.assertEqual(self.service.state(self.pid)['mileStock'], 23)
        self.assertEqual(self.service.overview(self.pid)['mileStock'], 23)
        self.assertEqual(self.service.records(self.pid,'items')['items'][0]['catalog']['name'], '舞里程 (maiMILE)')

    def test_mile_limit_and_invalid_stock(self):
        data = fixture()
        data['datasets']['items'][0].update(itemKind=13, itemId=1, stock=55, isValid=False)
        pid = self.service.import_snapshot(self.snapshot(payload=data))['id']
        self.assertEqual(self.service.state(pid)['mileStock'], 0)
        self.service.perform(pid, 'grant_mile', dict(amount=99999))
        with self.assertRaisesRegex(LocalActionError, '舞里程有效库存不能超过 99999'):
            self.service.perform(pid, 'grant_mile', dict(amount=1))
        self.assertEqual(self.service.state(pid)['mileStock'], 99999)
        self.assertEqual(self.service.state(pid)['historyTotal'], 1)

    def test_refresh_and_snapshot_preserve_mile_once(self):
        pid = self.imported()
        for amount in (12, 30):
            self.service.perform(pid, 'grant_mile', dict(amount=amount))
        data = fixture()
        data['datasets']['items'][0].update(itemKind=13, itemId=1, stock=100)
        self.snapshot(payload=data)
        for _ in range(2):
            self.service.refresh(pid)
            self.assertEqual(self.service.state(pid)['mileStock'], 142)
        out = self.root/'mile.json'
        self.service.export_snapshot(pid, out)
        restored = self.service.import_snapshot(out)['id']
        self.service.refresh(restored)
        self.assertEqual(self.service.state(restored)['mileStock'], 142)
        data['datasets']['items'][0]['stock'] = 99990
        self.snapshot(payload=data)
        self.service.refresh(pid)
        self.assertEqual(self.service.state(pid)['mileStock'], 99999)

    def test_ticket_batch_and_inventory(self):
        self.grant();state=self.service.state(self.pid);self.assertEqual(state['tickets']['activeStock'],3);self.assertEqual(len(state['tickets']['userChargeList']),1);self.assertEqual(state['historyTotal'],1)
    def test_same_operation_id_is_idempotent(self):
        operation=str(uuid.uuid4());payload=dict(ticketId=5,quantity=2,validDays=30)
        a=self.service.perform(self.pid,'grant_ticket',payload,operation);b=self.service.perform(self.pid,'grant_ticket',payload,operation)
        self.assertFalse(a['replayed']);self.assertTrue(b['replayed']);self.assertEqual(self.service.state(self.pid)['tickets']['activeStock'],2)
    def test_new_operation_same_parameters_is_allowed(self):
        self.grant();self.grant();self.assertEqual(self.service.state(self.pid)['tickets']['activeStock'],6)
    def test_same_uuid_different_parameters_rejected(self):
        operation=str(uuid.uuid4());self.service.perform(self.pid,'grant_ticket',dict(ticketId=5,quantity=2,validDays=30),operation)
        with self.assertRaises(ValueError):self.service.perform(self.pid,'grant_ticket',dict(ticketId=5,quantity=3,validDays=30),operation)
    def test_same_uuid_cannot_switch_account(self):
        operation=str(uuid.uuid4());payload=dict(ticketId=5,quantity=2,validDays=30);self.service.perform(self.pid,'grant_ticket',payload,operation);p2=self.service.create_profile('第二档案')
        with self.assertRaises(ValueError):self.service.perform(p2['id'],'grant_ticket',payload,operation)
    def test_account_inventory_isolation(self):
        self.grant();p2=self.service.create_profile('另一个');self.assertEqual(self.service.state(p2['id'])['tickets']['activeStock'],0)
    def test_expiration_is_computed_at_read_time(self):
        with patch('local_archive_backend.local_actions.time.time',return_value=100000):self.grant()
        with patch('local_archive_backend.local_actions.time.time',return_value=100000+8*86400):
            state=self.service.state(self.pid);self.assertEqual(state['tickets']['activeStock'],0);self.assertEqual(state['tickets']['expiredStock'],3)
    def test_ticket_constraints(self):
        for payload in [dict(ticketId=999,quantity=1,validDays=1),dict(ticketId=5,quantity=0,validDays=1),dict(ticketId=5,quantity=100,validDays=1),dict(ticketId=5,quantity=1,validDays=366),dict(ticketId=5,quantity=True,validDays=1)]:
            with self.assertRaises(ValueError):
                try:self.service.perform(self.pid,'grant_ticket',payload)
                except Exception as e:raise ValueError(str(e)) from e
        self.assertEqual(self.service.state(self.pid)['historyTotal'],0);self.assertEqual(self.service.overview(self.pid)['pending'],[])
    def test_unlock_includes_basic_permission_without_creating_score(self):
        r=self.service.perform(self.pid,'unlock_song',dict(musicId=8,kinds=['remaster']));self.assertEqual(r['kinds'],['music','remaster']);self.assertEqual(self.service.overview(self.pid)['counts']['music'],0)
    def test_existing_unlock_is_not_duplicated(self):
        p=dict(musicId=8,kinds=['master']);self.service.perform(self.pid,'unlock_song',p);r=self.service.perform(self.pid,'unlock_song',p)
        self.assertEqual(r['changedKinds'],[]);self.assertEqual(len(self.service.state(self.pid)['unlocks']),1)
    def test_local_items_have_real_catalog_names(self):
        self.grant();self.service.perform(self.pid,'unlock_song',dict(musicId=8,kinds=['master']));rows=self.service.records(self.pid,'items')['items'];self.assertTrue(all(row['catalog'].get('name') for row in rows))
    def test_live_mode_guard_retained(self):
        self.service.app.config['ARCHIVE_MODE']='live'
        with self.assertRaises(Exception):self.grant()
        with self.service.context():self.assertEqual(LocalTicket.query.count(),0)
    def test_pending_retry_uses_original_uuid(self):
        from local_archive_backend import local_actions
        with patch.object(local_actions,'grant_ticket',side_effect=OSError('synthetic disk failure')):
            with self.assertRaises(OSError):self.grant()
        pending=self.service.overview(self.pid)['pending'];self.assertEqual(len(pending),1)
        self.service.retry(self.pid,pending[0]['id']);self.assertEqual(self.service.overview(self.pid)['pending'],[]);self.assertEqual(self.service.state(self.pid)['tickets']['activeStock'],3)
    def test_restart_preserves_local_actions(self):
        self.grant();self.service.close();self.service=ArchiveService(self.root/'archive.db',CATALOG);self.assertEqual(self.service.state(self.pid)['tickets']['activeStock'],3)
    def test_concurrent_same_uuid_not_double_granted(self):
        op=str(uuid.uuid4());payload=dict(ticketId=5,quantity=2,validDays=10)
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:self.service.perform(self.pid,'grant_ticket',payload,op),range(2)))
        self.assertEqual(sum(not r['replayed'] for r in results),1);self.assertEqual(self.service.state(self.pid)['tickets']['activeStock'],2)
    def test_snapshot_import_all_eight_datasets(self):
        pid=self.imported();self.assertTrue(all(v==1 for v in self.service.overview(pid)['counts'].values()))
        for dataset in MODELS:self.assertEqual(self.service.records(pid,dataset)['total'],1)
    def test_snapshot_same_file_import_not_duplicate(self):
        path=self.snapshot();a=self.service.import_snapshot(path);b=self.service.import_snapshot(path);self.assertEqual(a['id'],b['id']);self.assertEqual(len(self.service.profiles()),2)
    def test_music_search_sort_filters_and_dx_stars(self):
        pid=self.imported();r=self.service.records(pid,'music',dict(q='合成',diff=2,minAchievement='100.4',comboStatus=2,sort='achievement',direction='desc'))
        self.assertEqual(r['total'],1);self.assertEqual(r['items'][0]['dxStars'],3);self.assertEqual(r['items'][0]['maxDx'],105)
        self.assertEqual(self.service.records(pid,'music',dict(diff=3))['total'],0)
    def test_unknown_metadata_does_not_guess_dx_from_achievement(self):
        payload=fixture();payload['datasets']['music'][0]['musicId']=9999;pid=self.service.import_snapshot(self.snapshot(payload=payload))['id'];self.assertIsNone(self.service.records(pid,'music')['items'][0]['dxStars'])
    def test_profile_private_identifiers_are_not_browsed(self):
        payload=fixture();payload['datasets']['profile'][0].update(accessCode='SECRET-DO-NOT-EXPORT',lastClientId='SECRET-CLIENT');pid=self.service.import_snapshot(self.snapshot(payload=payload))['id']
        record=self.service.records(pid,'profile')['record'];self.assertNotIn('accessCode',record);self.assertNotIn('lastClientId',record)
    def test_duplicate_music_snapshot_rolls_back(self):
        path=self.snapshot();pid=self.service.import_snapshot(path)['id'];payload=fixture();payload['datasets']['music']*=2;path.write_text(json.dumps(payload),encoding='utf8')
        with self.assertRaises(ValueError):self.service.refresh(pid)
        self.assertEqual(self.service.records(pid,'music')['total'],1)
    def test_wrong_account_snapshot_rolls_back(self):
        payload=fixture();payload['datasets']['music'][0]['userId']=5555
        with self.assertRaises(ValueError):self.service.import_snapshot(self.snapshot(payload=payload))
        self.assertEqual(len(self.service.profiles()),1)
    def test_missing_required_field_snapshot_rolls_back(self):
        payload=fixture();del payload['datasets']['music'][0]['playCount']
        with self.assertRaises(ValueError):self.service.import_snapshot(self.snapshot(payload=payload))
        self.assertEqual(len(self.service.profiles()),1)
    def test_refresh_preserves_own_tickets_unlocks_and_history(self):
        path=self.snapshot();pid=self.service.import_snapshot(path)['id'];self.service.perform(pid,'grant_ticket',dict(ticketId=5,quantity=2,validDays=30));self.service.perform(pid,'unlock_song',dict(musicId=8,kinds=['master']))
        payload=fixture();payload['datasets']['music'][0]['achievement']=1006000;path.write_text(json.dumps(payload),encoding='utf8');self.service.refresh(pid)
        self.assertEqual(self.service.state(pid)['tickets']['activeStock'],2);self.assertEqual(self.service.state(pid)['historyTotal'],2);self.assertEqual(len(self.service.state(pid)['unlocks']),1);self.assertEqual(self.service.records(pid,'music')['items'][0]['achievement'],1006000)
    def test_export_import_roundtrip_keeps_batches_and_local_history(self):
        self.grant();self.service.perform(self.pid,'unlock_song',dict(musicId=8,kinds=['remaster']));out=self.root/'export.json';self.service.export_snapshot(self.pid,out)
        target=ArchiveService(self.root/'target.db',CATALOG);self.services.append(target);target.create_profile('不相关档案');p=target.import_snapshot(out)
        state=target.state(p['id']);self.assertEqual(state['tickets']['activeStock'],3);self.assertEqual(len(state['unlocks']),1);self.assertEqual(state['historyTotal'],2)
    def test_export_refuses_overwriting_other_file(self):
        out=self.root/'existing.json';out.write_text('keep',encoding='utf8')
        with self.assertRaises(ValueError):self.service.export_snapshot(self.pid,out)
        self.assertEqual(out.read_text(encoding='utf8'),'keep')
    def test_local_archive_does_not_open_network_listener_or_connect(self):
        with patch.object(socket.socket,'bind',side_effect=AssertionError('no HTTP listener')),patch.object(socket.socket,'connect',side_effect=AssertionError('no network')):
            self.grant();self.service.state(self.pid);self.service.overview(self.pid)
    def test_legacy_import_readonly_and_does_not_import_sessions(self):
        source=ArchiveService(self.root/'legacy.db',CATALOG);p=source.create_profile('旧工具用户');source.perform(p['id'],'grant_ticket',dict(ticketId=5,quantity=3,validDays=30));source.perform(p['id'],'unlock_song',dict(musicId=8,kinds=['master']))
        with source.context():db.session.execute(db.text("INSERT INTO webSession(id,userId,upstreamToken,expiresAt) VALUES('synthetic',-1,'DO-NOT-COPY-SESSION',9999999999)"));db.session.commit()
        source.close();path=self.root/'legacy.db';before=hashlib.sha256(path.read_bytes()).hexdigest();preview=self.service.preview_legacy(path);self.assertEqual(len(preview['players']),1)
        imported=self.service.import_legacy(path)[0];self.assertEqual(self.service.state(imported['id'])['tickets']['activeStock'],3)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),before)
        with self.service.context():self.assertEqual(db.session.execute(db.text('SELECT count(*) FROM webSession')).scalar(),0)
        self.assertTrue(self.service.import_legacy(path)[0]['replayed'])
    def test_network_path_is_not_accepted_for_import(self):
        for value in ('https://example.com/file.db',r'\\server\share\file.db'):
            with self.assertRaises(ValueError):self.service.preview_legacy(value)
    def test_self_database_import_is_rejected(self):
        with self.assertRaises(ValueError):self.service.import_legacy(self.root/'archive.db')


if __name__=='__main__':unittest.main()
