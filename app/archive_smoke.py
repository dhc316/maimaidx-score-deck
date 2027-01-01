"""Native archive acceptance on a disposable factory installation only."""
import json,time
from pathlib import Path
from unittest.mock import patch
from archive_service import MODELS,DATASET_LABELS


def run_archive_smoke(app,capture):
    a=app.archive_page
    assert a is not None,'Archive initialization failed'
    def wait(test):
        end=time.monotonic()+15
        while time.monotonic()<end:
            app.update();time.sleep(.02)
            if test():return
        raise AssertionError('Archive UI timed out: '+a.status.cget('text'))
    wait(lambda:len(a.core.profiles())==0 and a.mail.empty())
    assert not a.profiles
    app.show_page('archive');app.update();capture('archive-empty')
    with patch('archive_ui.ctk.CTkInputDialog') as dialog:
        dialog.return_value.get_input.return_value='本地验收档案';a.new_profile()
    wait(lambda:a.profile_id is not None and a.metrics['music'].cget('text')=='0')
    uid=a.profile_id
    assert a.core.overview(uid)['rating'] is None
    a.tabs.set('本地工具');a.change_tab('本地工具')
    a.quantity.set('2');a.days.set('7')
    with patch('archive_ui.messagebox.askyesno',return_value=True):a.grant()
    wait(lambda:not a.writing and a.core.state(uid)['tickets']['activeStock']==2)
    row=next(r for r in app.service.catalog if r.get('levels') and r['music_id']<100000)
    a.unlock_id.set(str(row['music_id']));a.unlock_master.set(True);a.remaster.set(True)
    with patch('archive_ui.messagebox.askyesno',return_value=True):a.unlock()
    wait(lambda:not a.writing and a.core.overview(uid)['unlockedSongs']==1)
    a.mile_amount.set('2500')
    with patch('archive_ui.messagebox.askyesno',return_value=True):a.grant_mile()
    wait(lambda:not a.writing and a.core.overview(uid)['mileStock']==2500)
    assert a.core.overview(uid)['counts']['music']==0
    wait(lambda:'有效库存 2 张' in a.inventory_label.cget('text') and '舞里程 2500' in a.inventory_label.cget('text'))
    capture('archive-tools')
    # Synthetic snapshot contains no real player, login token or device identity.
    datasets={}
    for key,model in MODELS.items():
        values={c.name:(False if c.type.python_type is bool else 0) for c in model.__table__.columns if c.name not in ('id','userId','updateTime') and not c.nullable}
        datasets[key]=[values]
    datasets['profile'][0].update(username='界面验收 · 合成玩家',playerRating=12345,playCount=20,accessCode='synthetic-test-value',lastClientId='synthetic-device')
    datasets['music'][0].update(musicId=row['music_id'],level=row['levels'][0]['level'],achievement=1005000,deluxscoreMax=100,comboStatus=2,scoreRank=13,playCount=2)
    datasets['items'][0].update(itemKind=1,itemId=25,stock=1,isValid=True)
    datasets['maps'][0].update(mapId=10,distance=75,isClear=True)
    datasets['characters'][0].update(characterId=30,level=12,awakening=1,useCount=2)
    datasets['courses'][0].update(courseId=40,bestAchievement=1000000,playCount=1)
    datasets['login-bonuses'][0].update(bonusId=50,point=3,isCurrent=True)
    import runtime as rt
    source=rt.HOME/'build/archive-ui-fixture.json'
    source.write_text(json.dumps(dict(format='ScoreDesk.archive-snapshot/1',sourceUserId=12345678,name='快照验收',datasets=datasets),ensure_ascii=False),encoding='utf8')
    with patch('archive_ui.filedialog.askopenfilename',return_value=str(source)),patch('archive_ui.messagebox.askyesno',return_value=True):a.import_dialog()
    wait(lambda:len(a.profiles)==2 and a.profile_id!=uid)
    from archive_service import User,db
    with a.core.context():
        user=db.session.get(User,-a.profile_id);assert user.accessCode is None and user.lastClientId is None
    a.tabs.set('存档总览');a.change_tab('存档总览')
    wait(lambda:a.metrics['rating'].cget('text')=='12345');capture('archive-overview')
    a.tabs.set('资料浏览');a.change_tab('资料浏览')
    for key,title in DATASET_LABELS.items():
        a.dataset_choice.set(title);a.change_dataset(title)
        expected='资料项' if key in ('profile','options') else '曲目' if key=='music' else '名称'
        wait(lambda:a.table.heading(a.table['columns'][0],'text')==expected and bool(a.rows))
        app.update()
    a.dataset_choice.set(DATASET_LABELS['music']);a.change_dataset(DATASET_LABELS['music'])
    wait(lambda:a.table.heading(a.table['columns'][0],'text')=='曲目')
    assert a.sort_menu.get()=='达成率（万分比）'
    a.filter_dialog();app.update()
    dialog=next(w for w in a.winfo_children() if w.winfo_class()=='Toplevel' and w.title().startswith('筛选'))
    dialog.destroy();capture('archive-records')
    a.table.selection_set('0');a.record_detail();app.update()
    for w in list(a.winfo_children()):
        if w.winfo_class()=='Toplevel':w.destroy()
    app.geometry('1000x700');app.update();a.tabs.set('本地工具');a.change_tab('本地工具');app.update()
    if not app.winfo_ismapped():
        # Withdrawn Tk roots do not receive actual window-size changes.
        with patch.object(a,'winfo_width',return_value=int(740*a._get_widget_scaling())):a.layout_cards()
    wait(lambda:a._stacked and int(a.song_card.grid_info()['row'])==1)
    capture('archive-narrow');app.geometry('1440x840');app.update()
    export=rt.HOME/'build/archive-export.json';a.core.export_snapshot(uid,export)
    result=a.core.import_snapshot(export);assert a.core.state(result['id'])['tickets']['activeStock']==2
    app.show_page('settings')
    return dict(empty_factory=True,native_create=True,local_ticket_and_unlock=True,no_fake_scores=True,
                json_import_export=True,eight_dataset_views=True,filters_and_details=True,responsive_layout=True)
