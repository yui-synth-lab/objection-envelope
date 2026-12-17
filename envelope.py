#!/usr/bin/env python3
"""異議の封筒: local UTF-8 files and a JST review shelf."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

JST = timezone(timedelta(hours=9), "JST")
ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
ENC = "# 異議の封筒 v1"
REV = "# 読み直し v1"
FIELDS = ("## 決定", "## 異議", "## 再検討条件")
REVIEW_FIELD = "## いま読むと"
RESERVED = {ENC, REV, *FIELDS, REVIEW_FIELD}
ENVELOPE = """# 異議の封筒 v1
ID: {id}
決定日: {decided}
見直し日: {due}
声: {voice}
根拠: {basis}

## 決定
{decision}

## 異議
{objection}

## 再検討条件
{condition}
"""
REVIEW = """# 読み直し v1
封筒ID: {id}
見直し記録日: {day}

## いま読むと
{line}
"""


@dataclass(frozen=True)
class Envelope:
    id: str
    decided: date
    due: date
    decision: str
    objection: str
    condition: str
    voice: str = ""
    basis: str = ""


def today(now=None):
    now = now if now is not None else datetime.now(JST)
    if now.utcoffset() is None:
        raise ValueError("時刻にはタイムゾーンが必要です")
    return now.astimezone(JST).date()


def parse_date(s):
    if not DATE_RE.fullmatch(s):
        raise ValueError("日付は YYYY-MM-DD で入力してください")
    try:
        return date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"存在しない日付: {s}") from exc


def validate_id(value):
    if not ID_RE.fullmatch(value):
        raise ValueError("封筒IDは小文字ASCII英数字、ハイフン、下線のみです")
    return value


def clean_line(line):
    if len(line.splitlines(keepends=True)) != 1 or line.splitlines()[0] != line or any(ord(c)<32 and c not in "\t" for c in line) or not line.strip():
        raise ValueError("読み直しは空白以外の一行で入力してください")
    line = line.strip()
    if line in RESERVED:
        raise ValueError("読み直しに予約見出しは使用できません")
    return line


def parts(text, title, keys, headings, optional=()):
    if "\x00" in text:
        raise ValueError("NULを含むファイルです")
    lines=text.splitlines()
    if not lines or lines[0]!=title:
        raise ValueError("書式または版が違います")
    try:
        start=lines.index(headings[0])
    except ValueError as exc:
        raise ValueError("本文の必須見出しがありません") from exc
    meta={}
    for l in lines[1:start]:
        if not l.strip(): continue
        name, sep, item=l.partition(": ")
        if not sep and l.endswith(":") and l[:-1] in optional:
            name, sep, item=l[:-1],":",""
        if not sep or name not in (*keys,*optional) or name in meta:
            raise ValueError("不明または重複した項目です")
        meta[name]=item.strip()
    if not set(keys)<=meta.keys():
        raise ValueError("必須項目がありません")
    headings_found=[l for l in lines[start:] if l.strip() in RESERVED]
    if headings_found!=list(headings):
        raise ValueError("本文の見出しの順番・重複を確認してください")
    indexes=[lines.index(h,start) for h in headings]+[len(lines)]
    sections=["\n".join(lines[a+1:b]).strip() for a,b in zip(indexes,indexes[1:])]
    if not all(sections):
        raise ValueError("空欄の本文があります")
    return meta,sections


def parse_envelope(data, expected):
    m,body=parts(data.decode("utf-8"),ENC,("ID","決定日","見直し日"),FIELDS,("声","根拠"))
    if validate_id(m["ID"])!=expected:
        raise ValueError("ファイル名と封筒IDが一致しません（重複の可能性）")
    decided,due=parse_date(m["決定日"]),parse_date(m["見直し日"])
    if due<decided: raise ValueError("見直し日は決定日以降にしてください")
    return Envelope(expected,decided,due,*body,m.get("声",""),m.get("根拠",""))


def parse_review(data,e,day):
    m,body=parts(data.decode("utf-8"),REV,("封筒ID","見直し記録日"),(REVIEW_FIELD,))
    if validate_id(m["封筒ID"])!=e.id:
        raise ValueError("追記の封筒IDが一致しません")
    when=parse_date(m["見直し記録日"])
    if not e.due<=when<=day:
        raise ValueError("追記日は期日以降、今日以前にしてください")
    return when,clean_line(body[0])


class Box:
    def __init__(self,root):
        self.root=Path(root)

    def directory(self,name,create=False):
        q=self.root/name
        if q.is_symlink():
            raise ValueError(f"{name} は通常のフォルダを使ってください")
        if create: q.mkdir(parents=True,exist_ok=True)
        return q

    def file(self,name,id,create=False):
        return self.directory(name,create)/(validate_id(id)+".md")

    def files(self,name):
        return sorted(self.directory(name).glob("*.md"))

    @staticmethod
    def read(p):
        if p.is_symlink() or not p.is_file():
            raise ValueError("通常のMarkdownファイルではありません")
        return p.read_bytes()

    @staticmethod
    def write_new(p,data):
        # Same-directory temporary data; publish atomically without replacing p.
        fd,tmp=tempfile.mkstemp(prefix=".envelope-",dir=p.parent)
        try:
            with os.fdopen(fd,"wb") as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            try:
                os.link(tmp,p)
            except FileExistsError as exc:
                raise ValueError(f"{p.name} は既にあります。元のファイルを確認してください") from exc
        finally:
            Path(tmp).unlink(missing_ok=True)

    def inventory(self,day,errors):
        es,rv={},{}
        for p in self.files("envelopes"):
            try: es[p.stem]=parse_envelope(self.read(p),p.stem)
            except (OSError,ValueError) as exc: errors.append(f"envelopes/{p.name}: {exc}")
        for p in self.files("reviews"):
            try:
                if p.stem not in es: raise ValueError("対応する有効な封筒がありません（孤児の追記）")
                rv[p.stem]=parse_review(self.read(p),es[p.stem],day)
            except (OSError,ValueError) as exc: errors.append(f"reviews/{p.name}: {exc}")
        return es,rv

    def new(self,day):
        for _ in range(10):
            id="e-"+uuid.uuid4().hex
            if any(self.file(d,id).exists() for d in ("envelopes","reviews","drafts")):
                continue
            f=self.file("drafts",id,True)
            data=ENVELOPE.format(id=id,decided=day,due="",voice="",basis="",decision="",objection="",condition="")
            self.write_new(f,data.encode("utf-8"))
            return f
        raise ValueError("一意な封筒IDを作れませんでした")

    def seal(self,id):
        data=self.read(self.file("drafts",id))
        parse_envelope(data,id)
        self.write_new(self.file("envelopes",id,True),data)

    def get(self,id,day):
        e=parse_envelope(self.read(self.file("envelopes",id)),id)
        if e.due>day: raise ValueError("まだ読み直す日ではありません")
        return e

    def reflect(self,id,day,line):
        e=self.get(id,day)
        l=clean_line(line)
        data=REVIEW.format(id=e.id,day=day,line=l).encode("utf-8")
        parse_review(data,e,day)
        self.write_new(self.file("reviews",id,True),data)


def main(argv=None, *, now=None, inp=None, out=None, err=None):
    inp=sys.stdin if inp is None else inp
    out=sys.stdout if out is None else out
    err=sys.stderr if err is None else err
    ap=argparse.ArgumentParser(description="決めたことと、決めなかった言葉を残す。")
    ap.add_argument("--root",type=Path,default=Path.cwd(),help="封筒・追記の保存先")
    sp=ap.add_subparsers(dest="cmd",required=True)
    for cmd in ("new","shelf","seal","open","reflect"):
        p=sp.add_parser(cmd)
        if cmd in ("seal","open","reflect"): p.add_argument("id")
    a=ap.parse_args(argv)
    try:
        day=today(now)
        b=Box(a.root)
        if a.cmd=="new":
            print(b.new(day),file=out)
        elif a.cmd=="seal":
            b.seal(a.id)
            print(f"{a.id} を封じました。",file=out)
        elif a.cmd=="shelf":
            errors=[]
            es,rv=b.inventory(day,errors)
            for e in sorted(es.values(),key=lambda e:(e.due,e.id)):
                if e.due<=day and e.id not in rv:
                    print(f"{e.due}\t{e.id}",file=out)
            for e in errors: print(e,file=err)
            return 1 if errors else 0
        elif a.cmd=="open":
            e=b.get(a.id,day)
            p=b.file("reviews",e.id)
            print(b.read(b.file("envelopes",e.id)).decode("utf-8").rstrip(),file=out)
            if p.exists() or p.is_symlink():
                parse_review(b.read(p),e,day)
                print("\n"+b.read(p).decode("utf-8").rstrip(),file=out)
        else:
            if inp.isatty():
                print("いま読むと（空白以外の一行）：",file=err,flush=True)
                line=inp.readline().removesuffix("\n").removesuffix("\r")
            else:
                line=inp.read().removesuffix("\n").removesuffix("\r")
            b.reflect(a.id,day,line)
            print(f"{a.id} に、今日の一行を残しました。",file=out)
        return 0
    except (OSError,ValueError) as exc:
        print(f"確認してください: {exc}",file=err)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
