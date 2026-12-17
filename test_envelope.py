import concurrent.futures
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import envelope as e

AT=datetime(2027,1,15,15,0,tzinfo=timezone.utc)
BEFORE=datetime(2027,1,15,14,59,tzinfo=timezone.utc)

class Acceptance(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.b=e.Box(self.root)
    def create(self,id,due,decided="2027-01-01",kind="envelopes"):
        p=self.b.file(kind,id,True)
        p.write_text(e.ENVELOPE.format(id=id,due=due,decided=decided,decision="机を移さない。",
            objection="未来の特別な文面 "+id,condition="条件はまだ成立していない。",voice="",basis=""),encoding="utf-8")
        return p
    def cli(self,*args,now=AT,value=""):
        o,err=StringIO(),StringIO()
        status=e.main(["--root",str(self.root),*args],now=now,inp=StringIO(value),out=o,err=err)
        return status,o.getvalue(),err.getvalue()
    def test_boundary_shelf_order_and_future_hidden(self):
        for id,d in [("e-d","2027-01-16"),("e-c","2027-01-16"),("e-a","2027-01-15"),("e-e","2027-01-17")]:
            self.create(id,d)
        self.assertEqual(self.cli("shelf",now=BEFORE),(0,"2027-01-15\te-a\n",""))
        self.assertEqual(self.cli("shelf"),(0,"2027-01-15\te-a\n2027-01-16\te-c\n2027-01-16\te-d\n",""))
        self.assertEqual(self.cli("open","e-e")[0],1)
    def test_open_reflect_history_no_modification(self):
        p=self.create("e-x","2027-01-15"); pristine=p.read_bytes()
        self.assertIn("## 異議",self.cli("open","e-x")[1])
        self.assertIn("e-x",self.cli("shelf")[1])
        later=AT.replace(day=16)
        self.assertIn("e-x",self.cli("shelf",now=later)[1])
        for v in (" \n","a\nb\n","a\n\n"):
            self.assertEqual(self.cli("reflect","e-x",value=v)[0],1)
            self.assertIn("e-x",self.cli("shelf")[1])
        self.assertEqual(self.cli("reflect","e-x",value="今日の一行\n")[0],0)
        self.assertEqual(self.cli("shelf")[1],"")
        review=self.b.file("reviews","e-x")
        original=review.read_bytes()
        self.assertIn("今日の一行",self.cli("open","e-x")[1])
        self.assertEqual(self.cli("reflect","e-x",value="別の一行")[0],1)
        self.assertEqual(review.read_bytes(),original)
        self.assertEqual(p.read_bytes(),pristine)
    def test_atomic_race(self):
        p=self.create("e-r","2027-01-15"); old=p.read_bytes()
        with concurrent.futures.ThreadPoolExecutor() as ex:
            out=list(ex.map(lambda s:self.cli("reflect","e-r",value=s),["一","二"]))
        self.assertEqual(sorted(x[0] for x in out),[0,1])
        review=self.b.file("reviews","e-r")
        self.assertIn(e.parse_review(review.read_bytes(),e.parse_envelope(old,"e-r"),e.today(AT))[1],["一","二"])
        self.assertEqual(p.read_bytes(),old)
    def test_diagnostics_do_not_hide_good_entries(self):
        self.create("e-valid","2027-01-15")
        self.create("e-bad-date","2027-02-29")
        self.create("e-inverted","2027-01-14","2027-01-16")
        self.create("e-duplicate","2027-01-15").write_bytes(self.b.file("envelopes","e-valid").read_bytes())
        for id in ("e-valid","e-orphan"):
            self.b.file("reviews",id,True).write_text("壊れた追記",encoding="utf-8")
        status,out,err=self.cli("shelf")
        self.assertEqual(status,1)
        self.assertIn("e-valid",out)
        self.assertNotIn("e-bad-date",out)
        for name in ("e-bad-date","e-inverted","e-duplicate","e-orphan","reviews/e-valid"):
            self.assertIn(name,err)
        self.assertEqual(self.cli("open","../e-valid")[0],1)
    def test_new_then_seal_exclusive(self):
        result=self.cli("new")
        self.assertEqual(result[0],0)
        p=Path(result[1].strip())
        self.assertEqual(self.cli("shelf")[1],"")
        self.assertEqual(self.cli("seal",p.stem)[0],1)
        self.create(p.stem,"2027-01-16",kind="drafts")
        self.assertEqual(self.cli("seal",p.stem)[0],0)
        f=self.b.file("envelopes",p.stem); old=f.read_bytes()
        self.create(p.stem,"2027-01-17",kind="drafts")
        self.assertEqual(self.cli("seal",p.stem)[0],1)
        self.assertEqual(f.read_bytes(),old)
        self.assertNotEqual(self.b.new(e.today(AT)).stem,p.stem)
    def test_real_cli_no_site_packages_or_network_calls(self):
        self.create("e-local","2000-01-02","2000-01-01")
        script=Path(e.__file__).resolve()
        args=[sys.executable,"-I","-S",str(script),"--root",str(self.root)]
        def go(*cmd,data=None):
            return subprocess.run(args+list(cmd),input=data,capture_output=True,text=True,check=True).stdout
        self.assertIn("e-local",go("shelf"))
        go("reflect","e-local",data="静かな一行\n")
        self.assertEqual(go("shelf"),"")
        self.assertIn("静かな一行",go("open","e-local"))

if __name__=="__main__":
    unittest.main()
