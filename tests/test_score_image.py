"""Synthetic layout fixtures only; no player screenshots or personal records."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from score_image import JUDGES, NOTES, describe, import_payload, parse_tokens, read_image


def token(text, x, y, w=30, h=20, score=1):
    return dict(text=text, score=score, box=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]])


def fixture():
    rows = [token('8',180,0),token('Demo Song STD',180,30,250),token('98.1234% SSS FC+',10,70,300,35),
            token('FAST 5 LATE 7',10,115,200),token('DX分数99／105',230,115,170),
            token('Max Combo',10,145,100),token('19 / 35',10,170,90),
            token('Critical',100,210,40),token('Perfect',100,225,40),token('Perfect',180,220,40),
            token('Great',260,220,40),token('Good',340,220,40),token('Miss',420,220,40)]
    matrix = [[20,2,1,0,0],[5,1,0,0,0],[4,0,0,0,0],[0,0,0,0,0],[1,1,0,0,0]]
    for i,note in enumerate(NOTES):
        rows.append(token(note.title(),10,260+i*40,65))
        for j,value in enumerate(matrix[i]):
            rows.append(token(str(value),100+j*80,260+i*40,28))
    rows.extend([token('我的最高成绩',300,490,150),token('99.9999%',300,520,100,20)])
    catalog = [dict(music_id=8,movie_id=8,title='Demo Song',levels=[dict(level=0,maxNotes=10),dict(level=2,maxNotes=35),dict(level=3,maxNotes=60)]),
               dict(music_id=10008,movie_id=8,title='Demo Song',levels=[dict(level=2,maxNotes=35)])]
    return rows,catalog,matrix


class ScoreImages(unittest.TestCase):
    def test_layout_and_all_25_cells(self):
        rows,catalog,matrix=fixture();r=parse_tokens(rows,catalog)
        self.assertEqual(r['recognized_cells'],25)
        self.assertEqual(r['fields'],dict(achievement='98.1234',dx_score=99,max_combo=19,fast=5,late=7))
        self.assertEqual([[r['per_note_type_judges'][n][j] for j in JUDGES] for n in NOTES],matrix)
        self.assertEqual(r['match']['packet_music_id'],8);self.assertEqual(r['match']['difficulty_index'],2)
        self.assertEqual(r['warnings'],[])
    def test_missing_cell_does_not_shift_later_columns(self):
        rows,catalog,_=fixture();rows=[t for t in rows if not(t['text']=='2' and t['box'][0][0]==180)]
        r=parse_tokens(rows,catalog);self.assertEqual(r['recognized_cells'],24)
        tap=r['per_note_type_judges']['tap'];self.assertEqual(tap['perfect'],'');self.assertEqual(tap['great'],1);self.assertEqual(tap['miss'],0)
        self.assertIn('TAP/perfect',r['missing_fields'])
    def test_unknown_image_does_not_pick_a_default_song(self):
        r=parse_tokens([token('not a score',10,10)],fixture()[1]);self.assertIsNone(r['match']);self.assertFalse(r['candidates'])
        self.assertEqual(r['recognized_cells'],0)
    def test_ambiguous_difficulty_requires_selection(self):
        rows,catalog,_=fixture();catalog[0]['levels'].append(dict(level=1,maxNotes=35))
        self.assertIsNone(parse_tokens(rows,catalog)['match'])
    def test_missing_header_does_not_guess_columns(self):
        rows,catalog,_=fixture();rows=[t for t in rows if t['text']!='Good']
        self.assertEqual(parse_tokens(rows,catalog)['recognized_cells'],0)
    def test_dx_inconsistency_is_reported(self):
        rows,catalog,_=fixture();next(t for t in rows if t['text'].startswith('DX'))['text']='DX分数98/105'
        self.assertTrue(any('DX分98' in w for w in parse_tokens(rows,catalog)['warnings']))
    def test_low_confidence_cell_is_not_silently_accepted(self):
        rows,catalog,_=fixture();next(t for t in rows if t['text']=='20')['score']=.3
        r=parse_tokens(rows,catalog);self.assertEqual(r['recognized_cells'],24);self.assertIn('TAP/critical_perfect',r['missing_fields'])
    def test_import_replaces_one_track_and_requires_review(self):
        rows,catalog,_=fixture();r=parse_tokens(rows,catalog);before=copy.deepcopy(r)
        p=import_payload(r,r['match'],'local-image.png');self.assertFalse(p['confirmed']);self.assertEqual(p['difficulty_index'],2)
        p['per_note_type_judges']['tap']['perfect']=999;self.assertEqual(r,before)
        self.assertNotIn('rating',p);self.assertNotIn('played_at',p)
    def test_describe_includes_missing_value_notice(self):
        r=parse_tokens([],[]);self.assertIn('?',describe(r));self.assertIn('0 / 25',describe(r))
    def test_transparent_input_is_composited_on_white(self):
        from PIL import Image
        image=Image.new('RGBA',(4,4),(0,0,0,0));r=read_image(image)
        self.assertEqual(r.mode,'RGB');self.assertEqual(r.getpixel((0,0)),(255,255,255))


if __name__ == '__main__':unittest.main()
