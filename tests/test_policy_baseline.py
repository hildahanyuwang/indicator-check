# Baseline contract carried over from the project seed, 18 cases.
# The test bodies are the seed's, unchanged. Only the import moved, because the
# policy now lives in pipeline/policy.py instead of a standalone module. These
# are reported separately from the tests written for this repository: they are
# the behaviour that had to keep working, not new coverage.
import unittest
from pipeline.policy import decide, fixture, POP

class DecisionContract(unittest.TestCase):
    def setUp(self):
        self.req,self.rows=fixture()
    def check(self,status,reason,**kw):
        d=decide({**self.req,**kw},self.rows)
        self.assertEqual((d['status'],d.get("reason")),(status,reason))
        if status in ("BLOCK","CLARIFY"):
            self.assertNotIn("evidence",d)
        return d
    def test_same_year(self):
        d=self.check("READY",None)
        self.assertEqual(d['year'],2020)
        self.assertEqual([e["value"] for e in d["evidence"]],[7,4])
        self.assertIn("newer_observation_exists",d["warnings"])
    def test_totals(self): self.check("CLARIFY","confirm_measure",unit="deaths")
    def test_unspecified(self): self.check("CLARIFY","confirm_measure",unit=None)
    def test_causal(self): self.check("BLOCK","unsupported_operation",operation="attribute_effect")
    def test_state(self): self.check("BLOCK","unsupported_geography",level="state")
    def test_no_backfill(self): self.assertEqual(self.check("CLARIFY","year_unavailable",year=2021)['offered_year'],2020)
    def test_missing(self):
        self.rows[0]['value']=None
        self.check("BLOCK","no_common_year")
    def test_zero(self):
        self.rows[3]['value']=0
        self.assertEqual(self.check("READY",None)['year'],2021)
    def test_duplicate(self):
        self.rows.append(self.rows[0].copy())
        self.check("BLOCK","duplicate_observation")
    def test_snapshot(self):
        self.rows[2]['snapshot']="OLD"
        self.check("BLOCK","mixed_releases_or_definitions")
    def test_definition(self):
        self.rows[2]['definition_id']="OLD"
        self.check("BLOCK","mixed_releases_or_definitions")
    def test_aggregate(self): self.check("CLARIFY","choose_supported_pair",countries=['IND','WLD'])
    def test_no_source(self):
        del self.rows[1]['ref']
        self.check('BLOCK','missing_provenance')
    def test_metadata(self):
        self.rows[0]['unit']='persons'
        self.check('BLOCK','inconsistent_metadata')
    def test_footnote(self):
        self.rows[1]['footnote']='Definition differs'
        self.check('REVIEW',None)
    def test_invalid(self):
        self.rows[1]['value']=float('nan')
        self.check('BLOCK','invalid_value')
    def test_flagged(self):
        self.rows[3].update(value=9,obs_status="F")
        self.assertEqual(self.check("READY",None)['year'],2020)
    def test_different_series(self):
        self.check('BLOCK','no_common_year',code=POP,unit="persons")
if __name__=='__main__':unittest.main()
