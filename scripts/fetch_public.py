#!/usr/bin/env python3
"""공공기관(정부출연연구기관 등) 채용공고 중 전문연구요원 관련 공고 수집.

출처: 공공데이터포털 '재정경제부_공공기관 채용정보 조회서비스' (잡알리오)
      https://www.data.go.kr/data/15125273/openapi.do → DATA_GO_KR_KEY 로 활용신청 필요
남기는 공고
  1) 공고 제목·지원자격·우대조건에 전문연구요원/병역특례가 언급된 공고
  2) 전문연구요원 지정 연구기관(labs.json의 출연연·과기원 등)이 낸 연구직(석·박사) 공고
결과: site/data/public.json. 실패하면 상태 메시지만 남기고 이전 결과를 유지한다.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_jobs import KST, SITE, _homepage, _ymd, write_json  # noqa: E402
from fetch_bigco import http_get, norm  # noqa: E402

API = "https://apis.data.go.kr/1051000/recruitment/list"
OUT = SITE / "data" / "public.json"
LABS = SITE / "data" / "labs.json"
MIL_RE = re.compile(r"전문연구요원|병역특례|병역지정|대체복무")
RESEARCH_RE = re.compile(r"연구|박사후|post-?doc|포닥|R&D|Research", re.I)
SKIP_RE = re.compile(r"인턴|행정|사무|미화|경비|시설|운전|간호|의사|전공의|전임의|전문의|진료|교수요원|의무직|약무|임상|약사|조리|원장|감사|이사|별정직|기술직|대체근로")
# "병역특례 근무중인 자 제외", "전문연구요원 … 가능 채용분야 없음" 같은 문구는 모집이 아니다
NEG_RE = re.compile(r"(전문연구요원|병역특례|대체복무)[^.□ㅇ※]{0,40}(제외|없음|불가|지원할 수 없)")


def clean(v) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(v or "")))).strip()


def fetch_all(key: str) -> list[dict]:
    key = urllib.parse.unquote(key.strip())
    rows: list[dict] = []
    for page in range(1, 40):
        q = urllib.parse.urlencode({"serviceKey": key, "resultType": "json", "pageNo": page, "numOfRows": 500, "ongoingYn": "Y"})
        text = http_get(f"{API}?{q}", headers={"Accept": "application/json"})
        if text.lstrip().startswith("<"):
            raise RuntimeError("공공데이터포털 오류: " + clean(text)[:200])
        data = json.loads(text)
        items = data.get("result") or data.get("response", {}).get("body", {}).get("items") or []
        if isinstance(items, dict):
            items = items.get("item", [])
        total = data.get("totalCount") or data.get("response", {}).get("body", {}).get("totalCount")
        if not isinstance(items, list):
            raise RuntimeError("예상과 다른 응답: " + text[:200])
        rows.extend(items)
        print(f"  공공기관 page {page}: {len(items)}건 (누적 {len(rows)} / 전체 {total})")
        if page == 1 and items:
            print("  [확인용] 응답 필드:", sorted(items[0].keys()))
        if not items or len(items) < 500 or (total and len(rows) >= int(total)):
            break
        time.sleep(1)
    return rows


def pick(rows: list[dict], labs: list[dict], today: str) -> list[dict]:
    inst_labs = [(norm(l["name"]), l["name"]) for l in labs if "기업" not in l["type"] and "대학" not in l["type"]]
    out = {}
    for r in rows:
        g = lambda *ks: next((clean(r[k]) for k in ks if r.get(k)), "")
        sn = g("recrutPblntSn", "sn", "idx")
        inst, title = g("instNm"), g("recrutPbancTtl", "title")
        if not sn or not title:
            continue
        qual, pref = g("aplyQlfcCn"), g("prefCondCn", "prefCn")
        body = " ".join([title, qual, pref, g("scrnprcdrMthdExpln")])
        deadline = _ymd(g("pbancEndYmd"))
        if deadline and deadline < today:
            continue
        n = norm(inst)
        lab = next((nm for ln, nm in inst_labs if len(n) >= 4 and (ln == n or ln.startswith(n) or n.startswith(ln))), "")
        mil = bool(MIL_RE.search(body)) and not NEG_RE.search(body)
        edu = g("acbgCondNmLst", "acbgCondLst")
        research = bool(RESEARCH_RE.search(title)) and re.search(r"석사|박사", edu) and not SKIP_RE.search(title)
        if not (mil or (lab and research)):
            continue
        m = MIL_RE.search(body) if mil else None
        snippet = body[max(0, m.start() - 60): m.end() + 100] if m else ""
        out[sn] = {
            "id": sn, "company": inst, "title": title,
            "url": _homepage(g("srcUrl")) or f"https://job.alio.go.kr/recruitview.do?idx={sn}",
            "alio_url": f"https://job.alio.go.kr/recruitview.do?idx={sn}",
            "location": g("workRgnNmLst"), "job_type": g("hireTypeNmLst"), "education": edu,
            "experience": g("recrutSeNm"), "duty": g("ncsCdNmLst"),
            "posted": _ymd(g("pbancBgngYmd")), "deadline": deadline,
            "mil": mil, "lab": lab, "snippet": snippet,
        }
    return sorted(out.values(), key=lambda j: (not j["mil"], j["deadline"] or "9999"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-json", help="저장된 API 응답 (테스트용)")
    ap.add_argument("--today")
    args = ap.parse_args()
    now = datetime.now(KST)
    today = args.today or now.strftime("%Y-%m-%d")
    prev = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    labs = json.loads(LABS.read_text(encoding="utf-8"))["labs"] if LABS.exists() else []
    result = {"generated_at": now.isoformat(timespec="seconds"), "status": "ok", "jobs": prev.get("jobs", [])}
    try:
        if args.from_json:
            d = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
            rows = d.get("result", d)
        else:
            key = os.environ.get("DATA_GO_KR_KEY", "")
            if not key:
                raise RuntimeError("DATA_GO_KR_KEY가 없습니다.")
            print("공공기관 채용정보 수집 중...")
            rows = fetch_all(key)
        result["jobs"] = pick(rows, labs, today)
        result["scanned"] = len(rows)
        print(f"공공기관 진행 중 공고 {len(rows)}건 중 전문연 관련 {len(result['jobs'])}건 "
              f"(전문연 언급 {sum(j['mil'] for j in result['jobs'])}건)")
    except Exception as e:
        msg = str(e)
        if re.search(r"SERVICE_KEY|PERMISSION|ACCESS_DENIED|HTTP 401|HTTP 403|등록되지 않은", msg):
            msg = "공공데이터포털에서 '공공기관 채용정보 조회서비스' 활용신청이 필요해요. (기존 인증키 그대로, 활용신청만 추가)"
        result["status"] = msg
        print("공공기관 수집 실패:", msg)
    write_json(OUT, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
