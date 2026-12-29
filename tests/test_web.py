import io
import json
import unittest
from unittest.mock import patch
import os
import tempfile
import zipfile
import pandas as pd
from web_server import app, MAX_BYTES

class WebTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
    def req(self, payload, ext="csv", cfg=None, export=None):
        q = {"format":ext,"config":json.dumps(cfg or {})}
        if export: q["output"] = export
        return self.client.post("/api/export" if export else "/api/preview",
                                data=payload,query_string=q,content_type="application/octet-stream")
    def test_health_page_assets(self):
        for url in ["/","/health","/assets/app.js","/assets/style.css"]:
            r=self.client.get(url)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            r.close()
    def test_csv_clean(self):
        r=self.req(b"id,name\n001, ALICE \n001,alice\n002,\n",cfg={"remove_nulls":True,"drop_duplicates":True,"normalize_text":["name"]})
        self.assertEqual(r.status_code,200,r.json)
        self.assertEqual(r.json["preview"],[["001","alice"]])
        self.assertEqual(r.json["original_rows"],3)
    def test_xlsx(self):
        buffer=io.BytesIO()
        pd.DataFrame({"value":[" A ","a"],"other":[1,1]}).to_excel(buffer,index=False)
        r=self.req(buffer.getvalue(),"xlsx",{"normalize_text":["value"],"drop_duplicates":True})
        self.assertEqual(r.status_code,200,r.json)
        self.assertEqual(r.json["rows"],1)
    def test_export(self):
        for fmt in ["csv","xlsx"]:
            r=self.req(b"name,id\n=1+1,001\n",export=fmt)
            self.assertEqual(r.status_code,200)
            self.assertIn("attachment",r.headers["Content-Disposition"])
            if fmt=="csv": self.assertIn(b"'=1+1",r.data)
            else: self.assertEqual(pd.read_excel(io.BytesIO(r.data)).iloc[0,0],"'=1+1")
    def test_reject_invalid(self):
        for raw,ext in [(b"","csv"),(b"a,b\n1\n","csv"),(b"no","exe"),(b"invalid","xlsx")]:
            self.assertEqual(self.req(raw,ext).status_code,400)
        self.assertEqual(self.req(b"x"* (MAX_BYTES+1)).status_code,413)
        self.assertEqual(self.req(b"x\n1\n",cfg={"normalize_text":["notfound"]}).status_code,400)
    def test_xlsx_zip_limit(self):
        b=io.BytesIO()
        with zipfile.ZipFile(b,"w",compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("bomb",b"z"*(13*1024*1024))
        self.assertEqual(self.req(b.getvalue(),"xlsx").status_code,400)
    def test_advanced_transforms(self):
        raw=b"Full Name,Number,Date,Extra\n ALICE ,10,2026-01-01,X\n Bob ,bad,invalid,Y\n"
        cfg={"trim_text":["Full Name"],"upper_text":["Full Name"],"numeric_columns":["Number"],
             "date_columns":["Date"],"fill_columns":["Number"],"fill_strategy":"median",
             "drop_columns":["Extra"],"standardize_headers":True}
        r=self.req(raw,cfg=cfg)
        self.assertEqual(r.status_code,200,r.json)
        self.assertEqual(r.json["columns"],["full_name","number","date"])
        self.assertEqual(r.json["preview"],[["ALICE",10.0,"2026-01-01"],["BOB",10.0,None]])
        self.assertEqual(r.json["profile"][2]["missing"],1)

    def test_ai_consent_and_anonymized_plan(self):
        env={"NVIDIA_API_KEY":"test-key","NVIDIA_MODEL":"test-model","NVIDIA_PUBLIC_AI_ENABLED":"true"}
        raw=b"Personal Name,Account Number\n Alice ,001\n Bob ,002\n"
        q={"format":"csv"}
        headers={"Content-Type":"application/octet-stream"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,env), patch("web_server.AI_USAGE_FILE",tmp+"/usage.json"), patch("web_server.nvidia_request", return_value={"reason":"Trim text","trim_text":[0]}) as mock:
            self.assertTrue(self.client.get("/api/features").json["ai_enabled"])
            no_consent=self.client.post("/api/ai",query_string=q,data=raw,headers=headers)
            self.assertEqual(no_consent.status_code,400)
            self.assertFalse(mock.called)
            r=self.client.post("/api/ai",query_string=q,data=raw,headers={**headers,"X-AI-Consent":"yes"})
            self.assertEqual(r.status_code,200,r.json)
            self.assertEqual(r.json["config"]["trim_text"],["Personal Name"])
            sent=json.dumps(mock.call_args.args[0])
            for name in ("Personal Name","Account Number","Alice","Bob","001","002"):
                self.assertNotIn(name,sent)
            mock.return_value={"trim_text":[999]}
            r=self.client.post("/api/ai",query_string=q,data=raw,headers={**headers,"X-AI-Consent":"yes"})
            self.assertEqual(r.status_code,502)
            mock.return_value={"trim_text":[0]}
            self.assertEqual(self.client.post("/api/ai",query_string=q,data=raw,headers={**headers,"X-AI-Consent":"yes"}).status_code,200)
            self.assertEqual(self.client.post("/api/ai",query_string=q,data=raw,headers={**headers,"X-AI-Consent":"yes"}).status_code,429)
            with patch.dict(os.environ,{"NVIDIA_PUBLIC_AI_ENABLED":"false"}):
                self.assertFalse(self.client.get("/api/features").json["ai_enabled"])
                self.assertEqual(self.client.post("/api/ai",query_string=q,data=raw,headers={**headers,"X-AI-Consent":"yes"}).status_code,503)

    def test_cross_site_and_no_list(self):
        r=self.client.post("/api/preview?format=csv",data=b"a\n1",content_type="application/octet-stream",headers={"Sec-Fetch-Site":"cross-site"})
        self.assertEqual(r.status_code,403)
        self.assertEqual(self.client.get("/files").status_code,404)
        self.assertEqual(self.client.get("/download/123").status_code,404)

if __name__=="__main__": unittest.main()
