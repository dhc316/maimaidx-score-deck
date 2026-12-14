"""Synthetic OCR tokens for Japanese Munet headers, never personal records."""
import copy,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from score_image import parse_tokens
from test_score_image import fixture,token


class JapaneseTitles(unittest.TestCase):
    def setup_card(self,title='オーバーライド'):
        rows,catalog,_=fixture()
        for row in catalog:row['title']=title
        next(t for t in rows if 'Demo Song STD' in t['text'])['text']=title+'STD'
        return rows,catalog
    def test_japanese_suffix_needs_no_space(self):
        rows,catalog=self.setup_card();r=parse_tokens(rows,catalog)
        self.assertEqual(r['info']['title'],'オーバーライド');self.assertEqual(r['info']['display_id'],8)
        self.assertEqual(r['match']['packet_music_id'],8)
    def test_fullwidth_type_suffix_and_id(self):
        rows,catalog=self.setup_card();next(t for t in rows if t['text']=='8')['text']='ＩＤ：８'
        next(t for t in rows if t['text'].endswith('STD'))['text']='オーバーライドＳＴＤ'
        self.assertEqual(parse_tokens(rows,catalog)['match']['packet_music_id'],8)
    def test_wrapped_japanese_title(self):
        rows,catalog=self.setup_card('にっこり調査隊のテーマ')
        rows=[t for t in rows if not t['text'].endswith('STD')]
        # Put the ID first, the long title on two rows, then the type marker.
        next(t for t in rows if t['text']=='8')['box']=[[180,-50],[210,-50],[210,-30],[180,-30]]
        rows.extend([token('にっこり調査隊のテー',180,-15,250),token('マSTD',180,15,80)])
        r=parse_tokens(rows,catalog)
        self.assertEqual(r['info']['title'],'にっこり調査隊のテーマ');self.assertEqual(r['match']['packet_music_id'],8)
    def test_standalone_type_preserves_preceding_title(self):
        rows,catalog=self.setup_card('ヴァンパイア')
        next(t for t in rows if t['text'].endswith('STD'))['text']='STD'
        rows.append(token('ヴァンパイア',180,5,180,20))
        r=parse_tokens(rows,catalog);self.assertEqual(r['match']['packet_music_id'],8)
    def test_garbled_title_keeps_unique_id_type_notes_match(self):
        rows,catalog=self.setup_card('きゅうくらりん')
        next(t for t in rows if t['text'].endswith('STD'))['text']='XAYGG>⊆fSTD'
        r=parse_tokens(rows,catalog);self.assertEqual(r['match']['title'],'きゅうくらりん')
        self.assertTrue(any('请核对' in w and '曲名' in w for w in r['warnings']))
    def test_id_survives_when_title_and_type_are_missing(self):
        rows,catalog=self.setup_card();rows=[t for t in rows if not t['text'].endswith('STD')]
        catalog=catalog[:1]
        r=parse_tokens(rows,catalog);self.assertEqual(r['info']['display_id'],8);self.assertEqual(r['match']['packet_music_id'],8)
    def test_conflicting_positive_id_and_title_are_not_silently_overridden(self):
        rows,catalog=self.setup_card();other=copy.deepcopy(catalog[0]);other.update(music_id=9,movie_id=9,title='別の曲')
        catalog.append(other);next(t for t in rows if t['text'].endswith('STD'))['text']='別の曲STD'
        self.assertIsNone(parse_tokens(rows,catalog)['match'])
    def test_no_type_and_identical_std_dx_notes_remain_ambiguous(self):
        rows,catalog=self.setup_card();rows=[t for t in rows if not t['text'].endswith('STD')]
        self.assertIsNone(parse_tokens(rows,catalog)['match'])
    def test_similar_title_is_corrected_only_with_type_notes_and_clear_margin(self):
        rows,catalog=self.setup_card('にっこり調査隊のテーマ')
        rows=[t for t in rows if t['text']!='8'];next(t for t in rows if t['text'].endswith('STD'))['text']='にっこり調査隊のテーアSTD'
        r=parse_tokens(rows,catalog);self.assertEqual(r['match']['title'],'にっこり調査隊のテーマ')
        self.assertIn('近似',r['match']['matched_by'])
    def test_without_id_bad_title_never_guesses_from_note_count_alone(self):
        rows,catalog=self.setup_card();rows=[t for t in rows if t['text']!='8'];next(t for t in rows if t['text'].endswith('STD'))['text']='not-knownSTD'
        self.assertIsNone(parse_tokens(rows,catalog)['match'])
    def test_scores_and_all_numeric_cells_are_unchanged(self):
        rows,catalog=self.setup_card();r=parse_tokens(rows,catalog);old_rows,old_catalog,_=fixture();old=parse_tokens(old_rows,old_catalog)
        self.assertEqual(r['fields'],old['fields']);self.assertEqual(r['per_note_type_judges'],old['per_note_type_judges'])


if __name__=='__main__':unittest.main()
