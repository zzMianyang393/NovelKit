"""Local TXT corpus indexing and bounded, reproducible study sampling."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from .external import read_json, write_json
from .literary_study import source_packet
from .textutil import word_count
from .workflow import digest

HEADING = re.compile(r"(?m)^[ \t\u3000]*第[ \t]*([0-9０-９①-⑨⓪]+)[ \t]*章([^\n]*)$")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path, encoding):
    raw = Path(path).read_bytes()
    if encoding == "auto":
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = raw.decode(enc)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("无法严格解码，请显式指定编码")
    else:
        text = raw.decode(encoding)
    return raw, text.replace("\r\n", "\n").replace("\r", "\n"), encoding


def index(path, work, author, encoding="auto", expected_end=0):
    if not work.strip() or not author.strip() or type(expected_end) is not int or expected_end < 0 or expected_end > 1000000:
        raise ValueError("作品、作者或预期末章无效")
    raw, text, enc = load(path, encoding)
    heads = list(HEADING.finditer(text))
    if not heads:
        raise ValueError("未识别阿拉伯数字章节标题；不猜测分章")
    newlines = [m.start() for m in re.finditer("\n", text)]
    rows = []
    for i, h in enumerate(heads):
        number = int(unicodedata.normalize("NFKC", h[1]))
        end = heads[i+1].start() if i+1 < len(heads) else len(text)
        body_start = min(h.end()+1, end)
        body = text[body_start:end]
        row = dict(segment=i+1, number=number, heading=h[0].strip(), start=body_start, end=end,
                   heading_line=bisect_left(newlines, h.start())+1, body_line=bisect_left(newlines, body_start)+1,
                   chars=len(body), words=word_count(body), body_sha256=sha(body.encode("utf-8")), flags=[])
        if h[1] != str(number):
            row["flags"].append("noncanonical_number")
        if h[0].startswith((" ", "\t", "\u3000")):
            row["flags"].append("indented_heading")
        if not h[2].strip():
            row["flags"].append("titleless")
        if row["words"] < 150:
            row["flags"].append("short_body")
        rows.append(row)
    counts = Counter(r["number"] for r in rows)
    hashes = Counter(r["body_sha256"] for r in rows)
    for i, r in enumerate(rows):
        n = r["number"]
        if counts[n] > 1:
            r["flags"].append("duplicate_number")
        if hashes[r["body_sha256"]] > 1:
            r["flags"].append("identical_body")
        if n < 1 or (expected_end and n > expected_end):
            r["flags"].append("out_of_range")
        if i and n != rows[i-1]["number"]+1:
            r["flags"].append("sequence_break")
            rows[i-1]["flags"].append("next_sequence_break")
    # Mark a suspected false heading's previous segment as unsafe too.
    for i, r in enumerate(rows):
        if i and ("titleless" in r["flags"] or "indented_heading" in r["flags"]):
            rows[i-1]["flags"].append("possible_split_body")
    data = dict(protocol=1, work=work, author=author, encoding=enc, raw_bytes=len(raw),
                raw_sha256=sha(raw), normalized_chars=len(text), expected_end=expected_end,
                words=word_count(text), preface_end=heads[0].start(), segments=rows,
                missing_numbers=sorted(set(range(1,expected_end+1))-set(counts)) if expected_end else [],
                flag_counts=dict(Counter(f for r in rows for f in r["flags"])))
    data["index_id"] = digest(data)
    return data


def verified(path, manifest):
    if not isinstance(manifest,dict) or manifest.get("protocol") != 1:
        raise ValueError("索引协议无效")
    # Rebuild, not merely trust a caller-supplied offset/hash.
    expected = index(path, manifest["work"], manifest["author"], manifest["encoding"], manifest["expected_end"])
    if expected != manifest:
        raise ValueError("原始文件或索引内容变化，请重新索引")
    return load(path, manifest["encoding"])[1]


def sample(manifest, opening=3, strata=6, budget=36000, max_piece=12000):
    if any(type(x) is not int for x in (opening,strata,budget,max_piece)) or not 0<=opening<=10 or not 1<=strata<=50 or not 100<=budget<=500000 or not 100<=max_piece<=12000:
        raise ValueError("抽样预算无效")
    rows=manifest["segments"]
    eligible=[r for r in rows if not r["flags"] and 100<=r["chars"]<=max_piece]
    selected=[]; used=0; seen=set()
    def take(r, label):
        nonlocal used
        if r["segment"] not in seen and used+r["chars"]<=budget:
            selected.append(dict(segment=r["segment"], number=r["number"], reason=label, chars=r["chars"], body_sha256=r["body_sha256"]))
            seen.add(r["segment"]);used+=r["chars"]
    for r in eligible:
        if r["number"]<=opening:
            take(r,"opening")
    # Stratify by physical file order; never infer narrative arcs from equal bins.
    for i in range(strata):
        lo=i*len(rows)//strata+1; hi=(i+1)*len(rows)//strata
        candidates=[r for r in eligible if lo<=r["segment"]<=hi and r["segment"] not in seen]
        if candidates:
            take(min(candidates,key=lambda r:(abs(2*r["segment"]-lo-hi),r["segment"])),"stratum:"+str(i+1))
    plan=dict(protocol=1,index_id=manifest["index_id"],opening=opening,strata=strata,budget=budget,max_piece=max_piece,
              total_chars=used,eligible=len(eligible),selected=selected)
    plan["plan_id"]=digest(plan)
    return plan


def packets(path, manifest, plan, *, rights):
    if rights != "authorized_for_analysis":
        raise ValueError("需声明有权用于分析")
    text=verified(path,manifest)
    expected=sample(manifest,plan["opening"],plan["strata"],plan["budget"],plan["max_piece"])
    if plan!=expected:
        raise ValueError("抽样计划版本不一致")
    for item in plan["selected"]:
        row=manifest["segments"][item["segment"]-1]
        body=text[row["start"]:row["end"]]
        if sha(body.encode("utf-8"))!=row["body_sha256"]:
            raise ValueError("片段摘要不匹配")
        locator=f"segment={row['segment']}; chapter_label={row['number']}; lines={row['body_line']}-{row['body_line']+body.count(chr(10))}; normalized_offsets={row['start']}:{row['end']}"
        yield source_packet(manifest["work"],manifest["author"],"authorized_excerpt",
                            "local:sha256:"+manifest["raw_sha256"],locator,body,rights=rights)


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="action",required=True)
    a=sub.add_parser("index");a.add_argument("file",type=Path);a.add_argument("--work",required=True);a.add_argument("--author",required=True);a.add_argument("--encoding",default="auto");a.add_argument("--expected-end",type=int,default=0);a.add_argument("--out",type=Path,required=True)
    a=sub.add_parser("sample");a.add_argument("index",type=Path);a.add_argument("--opening",type=int,default=3);a.add_argument("--strata",type=int,default=6);a.add_argument("--budget",type=int,default=36000);a.add_argument("--out",type=Path,required=True)
    a=sub.add_parser("packets");a.add_argument("file",type=Path);a.add_argument("index",type=Path);a.add_argument("plan",type=Path);a.add_argument("--rights",required=True);a.add_argument("--out",type=Path,required=True)
    args=ap.parse_args(argv)
    try:
        if args.out.exists():
            raise ValueError("输出路径已存在")
        if args.action=="index":
            result=index(args.file,args.work,args.author,args.encoding,args.expected_end)
            write_json(args.out,result)
            summary=dict(segments=len(result["segments"]),flag_counts=result["flag_counts"],index_id=result["index_id"])
        elif args.action=="sample":
            result=sample(read_json(args.index),args.opening,args.strata,args.budget)
            write_json(args.out,result);summary=result
        else:
            items=list(packets(args.file,read_json(args.index),read_json(args.plan),rights=args.rights))
            args.out.mkdir(parents=True)
            for p in items:
                write_json(args.out/(p["source_id"]+".json"),p)
            summary=dict(packets=len(items))
        print(json.dumps(summary,ensure_ascii=False));return 0
    except (ValueError,TypeError,KeyError,OSError) as e:
        print(json.dumps(dict(status="blocked",error=str(e)),ensure_ascii=False));return 1


if __name__=="__main__":
    raise SystemExit(main())
