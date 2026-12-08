import copy,json,sys,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from service import DeskService,NOTES,JUDGES,normalize_numeric_inputs

class BlankCounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s=DeskService();cls.row=cls.s.catalog[0];cls.meta=cls.row['levels'][0];cls.notes=cls.meta['maxNotes']
    def payload(self):
        return dict(packet_music_id=self.row['music_id'],difficulty_index=self.meta['level'],achievement='101.0000',dx_score=self.notes*3,max_combo=self.notes,fast=0,late=0,confirmed=True,per_note_type_judges={n:{j:self.notes if n=='tap' and j=='critical_perfect' else 0 for j in JUDGES} for n in NOTES})
    def test_24_blank_judgments_equal_zeros(self):
        p=self.payload();before=self.s.validate(p)
        for values in p['per_note_type_judges'].values():
            for key,v in values.items():
                if v==0:values[key]=''
        self.assertEqual(self.s.validate(p),before);self.assertFalse(before[0]);self.assertEqual(before[1]['combo_status'],4)
    def test_sparse_matrix_omitted_cells_mean_zero(self):
        p=self.payload();before=self.s.validate(p);p['per_note_type_judges']={'tap':{'critical_perfect':self.notes}}
        self.assertEqual(self.s.validate(p),before)
    def test_whitespace_means_zero(self):
        p=self.payload();expected=self.s.validate(p)
        for row in p['per_note_type_judges'].values():
            for k,v in row.items():
                if v==0:row[k]=' \t '
        p.update(fast=' ',late='\t');self.assertEqual(self.s.validate(p),expected)
    def test_input_is_not_mutated(self):
        p=self.payload();p['per_note_type_judges']['hold']['miss']='';p['fast']='';original=copy.deepcopy(p)
        normalized=normalize_numeric_inputs(p);self.s.validate(p);self.assertEqual(original,p);self.assertEqual(normalized['fast'],0);self.assertEqual(normalized['per_note_type_judges']['hold']['miss'],0)
    def test_all_zero_count_fields_can_stay_blank(self):
        p=self.payload();p.update(achievement='0.0000',dx_score='',max_combo='',fast='',late='')
        p['per_note_type_judges']={'tap':{'miss':self.notes}}
        errors,m=self.s.validate(p);self.assertFalse(errors);self.assertEqual(m['dx'],0);self.assertEqual(m['combo_status'],0)
    def test_all_blank_judgments_still_fail_note_total(self):
        p=self.payload();p['per_note_type_judges']={};p.update(dx_score='',max_combo='',fast='',late='')
        errors,m=self.s.validate(p);self.assertTrue(any('判定合计0' in e for e in errors));self.assertFalse(any('非负整数' in e for e in errors));self.assertEqual(m['notes'],0)
    def test_bad_numbers_are_not_silently_zeroed(self):
        for bad in ('-1','1.2','abc',True,None,'2147483648'):
            with self.subTest(bad=bad):
                p=self.payload();p['per_note_type_judges']['tap']['great']=bad;self.assertTrue(self.s.validate(p)[0])
    def test_dx_mismatch_is_still_rejected(self):
        p=self.payload();p['dx_score']='';self.assertTrue(any('DX分0' in e for e in self.s.validate(p)[0]))
    def test_achievement_is_still_required(self):
        p=self.payload();p['achievement']='';self.assertTrue(any('达成率' in e for e in self.s.validate(p)[0]))
    def test_sync_zeros_preserve_constraints(self):
        p=self.payload();p.update(max_sync='',total_sync='');self.assertFalse(self.s.validate(p)[0])
        p.update(sync_status=4,player_num=2);self.assertTrue(any('大于0' in e for e in self.s.validate(p)[0]))
    def test_documentation_is_usage_not_change_log(self):
        text=(ROOT/'docs/详细使用说明.md').read_text(encoding='utf8')
        for n in range(1,10):self.assertIn('第%d步'%n,text)
        self.assertIn('留空按0计算',text)
        for word in ('开发','修复','旧版','交接','回归','空白不会自动当成0'):self.assertNotIn(word,text)

if __name__=='__main__':unittest.main()
