"""Lumina çalışma alanının kimlik doğrulamalı HTTP arayüzü."""
import base64
import binascii
import json
import difflib
from pathlib import PurePosixPath
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from project_store import Projects, active, decide, event, identifier, propose, safe_path, vacant
from project_documents import generate, ingest, CODE
import project_agent


class Name(BaseModel):
    name: str = Field(min_length=1,max_length=100)


class Command(BaseModel):
    role: str = Field(default="general",max_length=20)
    op: str = Field(max_length=30)
    revision: int = Field(ge=0)
    path: str = Field(default="",max_length=200)
    value: str = Field(default="",max_length=300000)
    token: str = Field(default="",max_length=40)
    paths: list[str] = Field(default_factory=list,max_length=6)


def view(p):
    def metadata(f):
        return {k:v for k,v in f.items() if k!="data"}
    out={**p,"files":{k:metadata(v) for k,v in p["files"].items()},
         "backups":[{"id":b["id"],"path":b["path"]} for b in p["backups"]]}
    out.pop("subject",None)
    if p["proposal"]:
        q=p["proposal"]
        out["proposal"]={**q,"new":metadata(q["new"]) if q.get("new") else None}
    if p["agent"]:
        out["agent"]={k:v for k,v in p["agent"].items() if k not in ("lease","context")}
        out["agent"]["busy"]=bool(p["agent"]["lease"])
    return out


def build_router(verify, repository, model, limit, notify=lambda:None):
    router=APIRouter(prefix="/api/v1/workspace")

    def owner(user=Depends(verify)):
        if user.get("guest") or not user.get("uid") or user["uid"].startswith("guest"):
            raise HTTPException(401,"Projeler için hesabınızla giriş yapın.")
        return user["uid"]

    @router.get("")
    def projects(uid=Depends(owner)):
        return repository().list(uid)

    @router.post("")
    def new(req:Name,uid=Depends(owner)):
        limit(uid)
        if not req.name.strip():
            raise HTTPException(422,"Proje adı gerekli.")
        def create(p):
            p["name"]=req.name.strip()
            event(p,"Proje oluşturuldu.")
        return view(repository().access(uid,identifier(),create,create=True))

    @router.get("/{pid}")
    def get(pid:str,uid=Depends(owner)):
        return view(repository().access(uid,pid))

    @router.get("/{pid}/download")
    def download(pid:str,path:str,proposal:str="",uid=Depends(owner)):
        p=repository().access(uid,pid)
        active(p)
        f=p["files"].get(safe_path(path))
        if proposal:
            q=p["proposal"]
            if not q or q["id"]!=proposal or q["path"]!=path or not q.get("new"):
                raise HTTPException(404,"Taslak bulunamadı.")
            f=q["new"]
        if not f:
            raise HTTPException(404,"Dosya bulunamadı.")
        return Response(base64.b64decode(f["data"]),media_type="application/octet-stream",
                        headers={"Content-Disposition":"attachment; filename*=UTF-8''"+quote(PurePosixPath(path).name),
                                 "Cache-Control":"private, no-store"})

    @router.post("/{pid}")
    def command(pid:str,req:Command,uid=Depends(owner)):
        limit(uid)
        repo=repository()
        def check(p):
            if p["rev"] != req.revision:
                raise HTTPException(409,"Proje güncellendi. Son durumu yenileyin.")
            if req.op!="restore-project":
                active(p)
        before=repo.access(uid,pid)
        check(before)
        op=req.op
        if op=="advance":
            return view(project_agent.advance(repo,uid,pid,req.token,req.revision,model))
        if op in ("folder","upload","generate","agent-file","edit","delete","move","recover"):
            path=safe_path(req.path)
        prepared=None
        if op=="upload":
            try:
                raw=base64.b64decode(req.value,validate=True)
            except (ValueError,binascii.Error):
                raise HTTPException(422,"Dosya verisi geçersiz.")
            prepared=ingest(path,raw)
        elif op in ("generate","edit","agent-file"):
            content=req.value
            if op=="agent-file":
                agent=before["agent"]
                if not agent or agent["status"]!="completed" or agent["id"]!=req.token:
                    raise HTTPException(409,"Tamamlanmış ajan çıktısı seçin.")
                if agent.get("role")!="coder" and PurePosixPath(path).suffix.lower()[1:] in CODE:
                    raise HTTPException(422,"Kaynak dosyasına yazmak için Lumina Coder ile bir değişiklik önerin.")
                content=agent["results"][-1]
                if agent.get("role")=="coder":
                    try:
                        change=json.loads(content)
                        if PurePosixPath(path).suffix.lower()[1:] not in CODE | {"txt","md","csv"} or not 1<=len(change["files"])<=6:
                            raise ValueError()
                        content=change["files"][path]
                        if not isinstance(content,str) or not isinstance(change["reason"],str):
                            raise ValueError()
                    except (KeyError,ValueError,TypeError):
                        raise HTTPException(422,"Ajan önerisindeki dosyanın tam yolunu seçin. Çıktı geçerli bir dosya önerisi içermelidir.")
            fmt=PurePosixPath(path).suffix.lower().lstrip(".")
            raw=generate(fmt,content)
            prepared=ingest(path,raw)
        def apply(p):
            check(p)
            if op=="rename":
                if not 0<len(req.value.strip())<=100:
                    raise HTTPException(422,"Proje adını kontrol edin.")
                p["name"]=req.value.strip()
            elif op=="trash":
                if p["proposal"]:
                    raise HTTPException(409,"Bekleyen değişiklik var.")
                p["proposal"]={"id":identifier(),"kind":"trash","path":p["name"],"dest":None,"new":None}
            elif op=="restore-project":
                p["deleted"]=False
            elif op=="folder":
                vacant(p,path)
                p["folders"].append(path)
            elif op=="agent-file" and before["agent"].get("role")=="coder":
                propose(p,"edit" if path in p["files"] else "create",path,new=prepared)
                original=p["files"].get(path,{})
                old=base64.b64decode(original.get("data","")).decode("utf-8-sig",errors="replace")
                p["proposal"]["reason"]=change["reason"][:1000]
                p["proposal"]["diff"]="\n".join(difflib.unified_diff(old.splitlines(),content.splitlines(),fromfile=path,tofile=path,lineterm=""))[:32000]
            elif op=="agent-file" and path in p["files"]:
                propose(p,"edit",path,new=prepared)
            elif op in ("upload","generate","agent-file"):
                vacant(p,path)
                p["files"][path]=prepared
            elif op in ("edit","delete","move"):
                if op=="move" and PurePosixPath(path).suffix.lower()!=PurePosixPath(req.value).suffix.lower():
                    raise HTTPException(422,"Taşıma sırasında dosya uzantısı korunmalıdır.")
                propose(p,op,path,new=prepared,dest=safe_path(req.value) if op=="move" else None)
            elif op in ("approve","reject"):
                q=p["proposal"]
                if q and q["kind"]=="trash" and q["id"]==req.token:
                    p["deleted"]=op=="approve"
                    if p["deleted"] and p["agent"] and p["agent"]["status"] not in ("completed","cancelled"):
                        p["agent"].update(status="paused",lease=None)
                    p["proposal"]=None
                else:
                    decide(p,req.token,op=="approve")
            elif op=="recover":
                b=next((b for b in p["backups"] if b["id"]==req.token),None)
                if not b:
                    raise HTTPException(404,"Yedek bulunamadı.")
                if PurePosixPath(path).suffix.lower()!=PurePosixPath(b["path"]).suffix.lower():
                    raise HTTPException(422,"Yedeğin özgün uzantısını kullanın.")
                vacant(p,path)
                p["files"][path]=b["file"]
            elif op=="agent":
                if not 1<=len(req.value.strip())<=2000:
                    raise HTTPException(422,"Hedef 1–2.000 karakter olmalıdır.")
                project_agent.start(p,req.value,req.paths,req.role)
            elif op in ("pause","resume","cancel"):
                project_agent.control(p,op)
            else:
                raise HTTPException(422,"Bilinmeyen işlem.")
            event(p,op+" · "+(req.path or p["name"]))
        result=view(repo.access(uid,pid,apply))
        if op in ("resume","agent"):
            notify()
        return result
    return router

