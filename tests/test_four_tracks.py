import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import runtime
import round_core
from music_timing import adaptive_plan,validate_plan as adaptive_validate
from round_modes import mode_from_label,mode_label,slot_labels,track_count
from service import DeskService
from timing_plans import custom_plan,validate_plan


class FourTracks(unittest.TestCase):
    def test_two_mode_and_slot_names(self):
        self.assertEqual(track_count('two'),2)
        self.assertEqual(mode_from_label('两首'),'two')
        self.assertEqual(mode_label('two'),'两首')
        self.assertEqual(slot_labels('two'),['第1首','第2首'])
    def test_four_mode_and_slot_names(self):
        self.assertEqual(track_count('four'),4);self.assertEqual(mode_from_label('四首'),'four')
        self.assertEqual(mode_label('four'),'四首');self.assertEqual(slot_labels('four'),['第1首','第2首','第3首','第4首'])
    def test_custom_intervals_preserve_every_total(self):
        for count in (1,2,3,4):
            for seconds in range(1,601):
                plan=custom_plan(seconds,count)
                self.assertEqual(sum(validate_plan(plan,count)),seconds);self.assertEqual(len(plan['track_intervals']),count)
    def test_four_adaptive_intervals_sum_to_audio_plus_60(self):
        durations=[dict(sample_count=n,sample_rate=10) for n in (11,22,33,44)]
        plan=adaptive_plan(durations)
        self.assertEqual(plan['round_seconds'],71);self.assertEqual(sum(adaptive_validate(plan,4)),71)
    def test_tampered_four_plan_is_rejected(self):
        plan=custom_plan(137,4);plan['track_intervals'][3]+=1
        with self.assertRaises(ValueError):validate_plan(plan,4)
    def test_unsupported_sizes_are_not_silently_truncated(self):
        for count in (0,5):
            with self.assertRaises(ValueError):custom_plan(150,count)
            with self.assertRaises(ValueError):round_core.validate_cases([{}]*count,150)
    def test_draft_mode_track_count_must_agree(self):
        service=DeskService.__new__(DeskService)
        for mode,count in (('four',3),('three',4),('single',4)):
            with self.assertRaises(ValueError):service.build_round(dict(mode=mode,tracks=[{}]*count))

    def assemble(self,ids):
        snapshot=dict(profile=dict(userData=dict(playCount=20,currentPlayCount=2,playerRating=100)),rows=[],rating=dict(userRating={}))
        before=copy.deepcopy(snapshot)
        cases=[dict(packet_music_id=i,dx_score=99,catalog_match=dict(title='Synthetic %s'%i)) for i in ids]
        def single(case,working,*args):
            uid=copy.deepcopy(working['profile']['userData']);uid['playCount']+=1;uid['currentPlayCount']+=1;uid['playerRating']+=1
            old=next((r for r in working['rows'] if r['musicId']==case['packet_music_id']),None)
            music=dict(musicId=case['packet_music_id'],level=2,playCount=(old['playCount'] if old else 0)+1)
            body=dict(upsertUserAll=dict(userData=[uid],userMusicDetailList=[music],userRatingList=[{}],userGamePlaylogList=[{}]),
                      userPlaylogList=[dict(comboStatus=0,syncStatus=0,playerNum=1,maxSync=0,totalSync=0)])
            return body,dict(before_rating=uid['playerRating']-1,after_rating=uid['playerRating'])
        with patch.object(round_core.single,'score_case'),patch.object(round_core.single,'build_payload',side_effect=single),patch.object(round_core.single.core,'spec',return_value=dict(achievement=981234)):
            body,summary=round_core.build_payload(cases,snapshot,None,None,1,1,1700000000,1700000137,123,None,custom_plan(137,4))
        self.assertEqual(snapshot,before)
        self.assertEqual([x['trackNo'] for x in body['userPlaylogList']],[1,2,3,4])
        nodes=body['upsertUserAll'];self.assertEqual(nodes['userGamePlaylogList'][0]['playTrack'],4)
        self.assertEqual(nodes['userData'][0]['playCount'],21);self.assertEqual(nodes['userData'][0]['currentPlayCount'],3)
        self.assertEqual(nodes['userData'][0]['playerRating'],104);self.assertEqual(summary['total_log_fields'],440)
        return nodes
    def test_four_different_songs_have_four_records(self):
        nodes=self.assemble([1,2,3,4]);self.assertEqual(len(nodes['userMusicDetailList']),4)
        self.assertTrue(all(row['playCount']==1 for row in nodes['userMusicDetailList']))
    def test_repeated_song_count_accumulates_within_four_track_round(self):
        nodes=self.assemble([1,1,1,1]);self.assertEqual(len(nodes['userMusicDetailList']),1)
        self.assertEqual(nodes['userMusicDetailList'][0]['playCount'],4)


if __name__=='__main__':unittest.main()
