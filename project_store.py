"""Sahipliğe göre ayrılmış, işlem içinde sürümlenen proje kayıtları."""
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import PurePosixPath

from fastapi import HTTPException


def identifier():
    return uuid.uuid4().hex


def safe_path(value):
    if not isinstance(value, str) or len(value) > 200:
        raise HTTPException(422, "Yol çok uzun veya geçersiz.")
    parts = value.split("/")
    if any(not p.strip() or p in (".", "..") or len(p) > 100 or
           any(ord(c) < 32 or c in '\\:*?"<>|' for c in p) for p in parts):
        raise HTTPException(422, "Geçersiz proje yolu.")
    return str(PurePosixPath(*parts))


class Projects:
    def __init__(self, db, local_path):
        self.db = db
        self.local_path = local_path

    def owner(self, uid):
        return hashlib.sha256(uid.encode()).hexdigest()

    def collection(self, uid):
        return self.db.collection("lumina_project_records")

    def connection(self):
        db = sqlite3.connect(self.local_path, timeout=10)
        db.execute("CREATE TABLE IF NOT EXISTS projects(owner TEXT, id TEXT, body TEXT, PRIMARY KEY(owner,id))")
        return db

    def list(self, uid):
        if self.db is not None:
            # Proje kimliği belge gövdesinde de saklanır.
            from google.cloud.firestore_v1.base_query import FieldFilter
            query = self.collection(uid).where(filter=FieldFilter("subject","==",uid))
            return [s.to_dict() for s in query.select(["id","name","deleted","rev"]).stream()]
        with closing(self.connection()) as db:
            return [dict(id=i,name=n,deleted=bool(d),rev=r) for i,n,d,r in db.execute(
                "SELECT id,json_extract(body,'$.name'),json_extract(body,'$.deleted'),json_extract(body,'$.rev') FROM projects WHERE owner=?", (self.owner(uid),))]

    def runnable(self):
        if self.db is not None:
            from google.cloud.firestore_v1.base_query import FieldFilter
            docs = self.db.collection("lumina_project_records").where(
                filter=FieldFilter("running","==",True)).select(["subject","id","until"]).stream()
            for snap in docs:
                meta=snap.to_dict()
                if meta["until"]<=time.time():
                    yield meta["subject"],meta["id"]
        else:
            with closing(self.connection()) as db:
                for uid,pid in db.execute("""SELECT json_extract(body,'$.subject'),id FROM projects
                    WHERE json_extract(body,'$.agent.status')='running'
                    AND (json_extract(body,'$.agent.lease') IS NULL OR json_extract(body,'$.agent.until')<=?)""",(time.time(),)):
                    yield uid,pid

    def access(self, uid, pid, change=None, create=False):
        def apply(p):
            if p is None and not create:
                raise HTTPException(404, "Proje bulunamadı.")
            if create and p is not None:
                raise HTTPException(409, "Proje zaten var.")
            if change is None:
                return p
            p = p or {"subject":uid,"id":pid,"rev":0,"files":{},"folders":[],"history":[],"backups":[],"proposal":None,"agent":None,"deleted":False}
            change(p)
            p["rev"] += 1
            encoded = json.dumps(p, ensure_ascii=False).encode()
            if len(encoded) > 780000:
                raise HTTPException(413, "Proje kayıt sınırı aşıldı. Daha küçük dosyalar kullanın.")
            return p

        if self.db is not None:
            from google.cloud import firestore
            ref = self.collection(uid).document(self.owner(uid)+"-"+pid)
            def unpack(snapshot):
                data = snapshot.to_dict()
                return json.loads(data["body"]) if data else None
            if change is None:
                return apply(unpack(ref.get()))
            @firestore.transactional
            def transact(tx):
                p = apply(unpack(ref.get(transaction=tx)))
                tx.set(ref, {"id":pid,"name":p["name"],"rev":p["rev"],"deleted":p["deleted"],
                             "subject":uid,"running":(p["agent"] or {}).get("status")=="running",
                             "until":(p["agent"] or {}).get("until",0) if (p["agent"] or {}).get("lease") else 0,
                             "body":json.dumps(p,ensure_ascii=False).encode()})
                return p
            return transact(self.db.transaction())
        with closing(self.connection()) as db, db:
            if change:
                db.execute("BEGIN IMMEDIATE")
            key = (self.owner(uid),pid)
            row = db.execute("SELECT body FROM projects WHERE owner=? AND id=?",key).fetchone()
            p = apply(json.loads(row[0]) if row else None)
            if change:
                db.execute("INSERT OR REPLACE INTO projects VALUES(?,?,?)",(*key,json.dumps(p,ensure_ascii=False)))
            return p


def event(p, message):
    p["history"] = (p["history"] + [{"time":int(time.time()),"text":message}])[-50:]


def active(p):
    if p["deleted"]:
        raise HTTPException(409, "Önce projeyi geri yükleyin.")


def vacant(p, path):
    if path in p["files"] or path in p["folders"]:
        raise HTTPException(409, "Bu yolda bir kayıt var.")
    parent = str(PurePosixPath(path).parent)
    if parent != "." and parent not in p["folders"]:
        raise HTTPException(422, "Üst klasör bulunamadı.")


def propose(p, kind, path, new=None, dest=None):
    active(p)
    if p["proposal"]:
        raise HTTPException(409, "Önce bekleyen değişikliği onaylayın veya reddedin.")
    if kind == "create":
        vacant(p,path)
    elif path not in p["files"]:
        raise HTTPException(404, "Dosya bulunamadı.")
    if dest:
        vacant(p,dest)
    p["proposal"] = {"id":identifier(),"kind":kind,"path":path,"dest":dest,"new":new}


def decide(p, token, approve):
    active(p)
    q = p["proposal"]
    if not q or token != q["id"]:
        raise HTTPException(409, "Değişiklik isteği güncel değil.")
    if approve:
        path = q["path"]
        if q["kind"] == "create":
            vacant(p,path)
            p["files"][path]=q["new"]
            p["proposal"]=None
            event(p,"Onaylandı · "+path)
            return
        old = p["files"][path]
        p["backups"] = (p["backups"] + [{"id":identifier(),"path":path,"file":old}])[-3:]
        if q["kind"] == "edit":
            p["files"][path] = q["new"]
        else:
            if q["kind"] == "move":
                vacant(p,q["dest"])
                p["files"][q["dest"]] = old
            del p["files"][path]
        event(p,"Onaylandı · " + path)
    p["proposal"] = None

