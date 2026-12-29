#!/usr/bin/env python3
"""법원 방문 순서표(2·4·5차). 1차는 매각기일 하루 단위 전국 조회로 따로 적는다. 저장된 일정만 읽으며 법원 사이트에는 접속하지 않는다.
법원 사이 대기는 2~3분 중 긴 3분, 페이지당 12초로 보수적으로 계산한다."""
import argparse, collections, datetime as dt, json, math, sys
from pathlib import Path
PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))
GAP, PAGE, REST, SESSION = 180, 12, 600, 960

def load(date):
    import s1_schedule_refresh as s1
    src, items = s1.load_previous_snapshot(date)
    return src, list(items.values())

def hm(t):
    return f"{int(t)//3600:02d}:{int(t)%3600//60:02d}"

class Clock:
    """시작·대기·휴식을 계산한다. 한 묶음(대기 포함)은 16분 이하."""
    def __init__(self, start, end):
        self.t, self.end, self.sess, self.last = start, end, None, None
    def visit(self, stage, pages):
        dur = pages * PAGE
        if self.sess is None:
            start, new = self.t, True
        elif stage != self.last or self.t + GAP + dur - self.sess > SESSION:
            start, new = self.t + REST, True
        else:
            start, new = self.t + GAP, False
        if start + dur > self.end:
            return None
        if new:
            self.sess = start
        self.t, self.last = start + dur, stage
        return start, self.t

def rows_by_date():
    """목록 행 수(한 물건에 여러 행)를 원본에서 센다. 전국 조회 페이지는 물건 수가 아니라 행 수로 정해진다."""
    import s1_schedule_refresh as s1
    seen = collections.Counter()
    for f in Path(s1.FALLBACK_RAW_SCHEDULE).glob("*/*.json"):
        js = json.loads(f.read_text())
        rows = (js.get("rows") if isinstance(js.get("rows"), list) else s1.cparse.list_rows(js)[0]) if isinstance(js, dict) else []
        for r in rows:
            seen[s1._norm_date(s1.cparse.norm_item(r).get("sale_date"))] += 1
    return seen

def build(date, items, cfg, end="07:40", rows=None):
    h, m = map(int, end.split(":"))
    last = (dt.date.fromisoformat(date) + dt.timedelta(days=cfg["schedule_window_days"])).isoformat()
    rows = rows_by_date() if rows is None else rows
    by, name, n_date = collections.defaultdict(lambda: collections.defaultdict(list)), {}, collections.Counter()
    for i in items:
        d, cc = i.get("sale_date_iso"), i.get("court_code")
        if d and cc:
            by[cc][d].append(i); name[cc] = i.get("court"); n_date[d] += 1
    dates = sorted(d for d in n_date if date <= d <= last)
    # 원본에 없는 날짜는 물건 1건당 1.8행으로 어림한다.
    s1 = [(d, math.ceil((rows.get(d) or n_date[d] * 1.8) / 50)) for d in dates]
    prevs = sorted(d for d in n_date if d < date); prev = prevs[-1] if prevs else None
    res = sorted((cc for cc in by if prev and prev in by[cc]), key=lambda cc: (len(by[cc][prev]), cc))
    today = sorted((cc for cc in by if date in by[cc]), key=lambda cc: (len(by[cc][date]), cc))
    b = cfg["budget"]
    # 매각결과 페이지: 12/28 다섯 법원 820건이 32페이지였다. 25건당 1페이지로 잡는다.
    v2 = [("2", cc, math.ceil(len(by[cc][prev]) / 25), prev) for cc in res]
    v4 = [("4", None, n, None) for n in (7, 7, 6)]
    half, v5 = b["5"] // 2, []          # 사건당 2페이지
    if today:
        share, extra = divmod(half, len(today))
        v5 = [("5", cc, 2 * (share + (n < extra)), date) for n, cc in enumerate(today) if share + (n < extra)]

    def run(groups):
        clock = Clock(6 * 3600, h * 3600 + m * 60)
        nat, before, after, used = [], [], [], collections.Counter()
        def national(d, pages):
            # 날짜가 바뀌면 10분 휴식. 단계 이름을 날짜별로 달리해 Clock이 휴식을 넣게 한다.
            ok = used["1"] + pages <= b["1"] and pages * PAGE <= SESSION and not any("start" not in x for x in nat)
            slot = clock.visit("1:" + d, pages) if ok else None
            if slot: used["1"] += pages
            nat.append({"sale_date": d, "est_pages": pages, "courts": sorted(name[c] for c in by if d in by[c]),
                        **({"start": hm(slot[0]), "end": hm(slot[1]), "status": "08시 전 예정"} if slot else {"status": "미확인"})})
        if s1 and s1[0][0] == date:
            national(*s1[0])
        for g in groups:
            blocked = False
            for stage, cc, pages, sale in g:
                row = {"stage": stage, "court_code": cc, "court": name.get(cc, "변경 의심 법원"),
                       "sale_date": sale, "est_pages": pages}
                slot = None if blocked or used[stage] + pages > b[stage] else clock.visit(stage, pages)
                if slot:
                    used[stage] += pages
                    before.append({**row, "start": hm(slot[0]), "end": hm(slot[1]),
                                   "status": "일부완료 예정" if stage == "5" else "08시 전 예정"})
                else:
                    blocked = True; after.append({**row, "status": "미확인"})
        for d, pages in s1[len(nat):]:
            national(d, pages)
        after.sort(key=lambda x: {"5": 0, "2": 1, "4": 2}[x["stage"]])
        return nat, before, after, clock

    out, order = run([v2, v4, v5]), "2-4-5"
    if out[2]:
        # 다 들어가지 않는 날: 결과 한 묶음(최대 5곳) 뒤 당일 문건·송달을 먼저, 남는 시간에 결과 나머지와 변경 확인.
        out, order = run([v2[:5], v5, v2[5:], v4]), "2(최대 5곳)-5-2-4"
    nat, before, after, clock = out
    return {"date": date, "previous_sale_date": prev, "stage_order": order,
            "basis": {"court_gap_sec": GAP, "page_sec": PAGE, "rest_sec": REST, "session_sec": SESSION, "collect_end": end},
            "court_requests_end": hm(clock.t), "s1_nationwide_by_date": nat, "before_08": before, "after_08": after}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--date", required=True); ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    src, items = load(a.date)
    r = build(a.date, items, json.loads((PIPE / "pipeline_config.json").read_text()))
    r["schedule_source"] = src
    out = json.dumps(r, ensure_ascii=False, indent=2)
    if a.write:
        p = PIPE / "court_queue"; p.mkdir(exist_ok=True); (p / f"{a.date}.json").write_text(out)
    for x in r["s1_nationwide_by_date"]: print("s1", x["sale_date"], x["est_pages"], x.get("start"), x.get("end"), x["status"])
    for k in ("before_08", "after_08"):
        for x in r[k]: print(k, x["stage"], x["court"], x["est_pages"], x.get("start"), x.get("end"))
    print("end", r["court_requests_end"], r["stage_order"])
if __name__ == "__main__": main()
