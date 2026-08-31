"""공개 배포용 데모 데이터 생성기.

실제 회사 엑셀은 단 한 줄도 읽지 않는다. 가상의 고객·부품·오더 정보를 무작위로
처음부터 만들어, 30일치 스냅샷을 메모리 상에서 시뮬레이션한 뒤 psd_core.py의
행 조립 로직(_build_log_row, _build_closed_row)을 그대로 재사용해
data/psd_log.csv, data/closed.csv를 생성한다.

실행: python make_demo_data.py
"""
import random
from datetime import datetime, timedelta

import pandas as pd

from psd_core import (
    CLOSED_COLUMNS,
    CLOSED_PATH,
    DATA_DIR,
    KEY,
    PSD_LOG_COLUMNS,
    PSD_LOG_PATH,
    _build_closed_row,
    _build_log_row,
)

random.seed(42)

# ── 가상 참조 데이터 ──────────────────────────────────────────────
CUSTOMERS = [
    "Northwind Devices", "Aurora Systems", "Kestrel Components", "Vantage Semiconductors",
    "Meridian Electronics", "Solace Industries", "Pinnacle Micro", "Halcyon Circuits",
    "Lumen Technologies", "Bramblewood Systems", "Ironclad Devices", "Nimbus Electronics",
]
FABS = ["FAB-A", "FAB-B", "FAB-C", "FAB-D"]
CSRS = ["Alex Kim", "Jordan Lee", "Sam Park", "Casey Yoon", "Riley Cho"]
LATE_CODES = [
    "CAP", "CRD", "CTX", "CUS", "DIE", "DSG", "ENG", "EQT", "EXP", "FAB", "HLD",
    "IMP", "INT", "MAT", "MFG", "ORE", "OSC", "PIN", "QAL", "SUB", "VEN", "YLD",
]
SHIP_TEXTS = [
    "WAFER DELAY", "ALLOCATION HOLD", "CUSTOMER PUSH OUT", "YIELD ISSUE",
    "TEST HOLD", "EQUIPMENT DOWN", "EXPORT HOLD",
]
REASON_OPTIONS = [
    "웨이퍼 지연", "Allocation", "수율 이슈", "테스트·품질 홀드",
    "고객 요청 연기", "Credit block", "수출·통관", "입력 오류 추정", "기타",
]
MEMO_SAMPLES = [
    "고객 확인 완료", "PM 컨펌 대기", "재고 이슈로 조정", "웨이퍼 투입 지연 반영", "생산 스케줄 재조정",
]


def make_materials(n=40):
    codes = set()
    while len(codes) < n:
        codes.add(f"DM-{random.randint(1000, 9999)}{random.choice('ABCD')}")
    return sorted(codes)


MATERIALS = make_materials()

N_DAYS = 30
_now = datetime.now()
TODAY = datetime(_now.year, _now.month, _now.day)
DATES = [TODAY - timedelta(days=(N_DAYS - 1 - i)) for i in range(N_DAYS)]

INITIAL_ORDERS = 200
START_ORDER_NO = 700001


def weighted_late_code() -> str:
    return "#" if random.random() < 0.4 else random.choice(LATE_CODES)


def weighted_ship_text() -> str:
    return "#" if random.random() < 0.67 else random.choice(SHIP_TEXTS)


def random_delta_days() -> int:
    """대부분은 소폭 지연, 일부는 단축."""
    if random.random() < 0.65:
        return random.randint(3, 45)
    return -random.randint(2, 25)


# ── 오더 풀 관리 ──────────────────────────────────────────────────
_next_order_no = START_ORDER_NO


def spawn_order(current_date: datetime, info: dict, live_keys: list) -> list:
    """새 오더 1건(스케줄라인 20% 확률로 2~3개)을 만들어 info/live_keys에 등록한다."""
    global _next_order_no
    order = _next_order_no
    _next_order_no += 1
    item = 10

    n_sched = 1
    if random.random() < 0.20:
        n_sched = random.choices([2, 3], weights=[0.7, 0.3])[0]

    customer = random.choice(CUSTOMERS)
    end_customer = customer if random.random() < 0.7 else random.choice(CUSTOMERS)
    material = random.choice(MATERIALS)
    base_qty = random.randint(20, 800)
    unit_price = random.uniform(15, 900)
    fab = random.choice(FABS)
    csr = random.choice(CSRS)
    base_psd = current_date + timedelta(days=random.randint(5, 90))
    requested = base_psd + timedelta(days=random.randint(-10, 15))

    new_keys = []
    for s in range(1, n_sched + 1):
        key = (order, item, s)
        qty = max(1, base_qty + random.randint(-50, 50))
        info[key] = dict(
            customer=customer,
            end_customer=end_customer,
            material=material,
            qty=qty,
            value=round(qty * unit_price, 2),
            fab=fab,
            csr=csr,
            psd=base_psd + timedelta(days=random.randint(-3, 3)),
            requested=requested,
        )
        live_keys.append(key)
        new_keys.append(key)
    return new_keys


def build_snapshot_df(keys: list, info: dict) -> pd.DataFrame:
    rows = []
    for key in keys:
        order, item, sched = key
        d = info[key]
        rows.append({
            "Sales document": order,
            "Sales Document Item": item,
            "Schedule Line": sched,
            "Projected Shipment Date": pd.Timestamp(d["psd"]),
            "Customer Requested Delivery Date": pd.Timestamp(d["requested"]),
            "On-Time Delivery date": pd.NaT,
            "Backlog Qty": d["qty"],
            "Backlog Value": d["value"],
            "Customer number (Heading)": d["customer"],
            "End customer (Heading)": d["end_customer"],
            "Material": d["material"],
            "Late Code - Key": weighted_late_code(),
            "Projected Ship Text": weighted_ship_text(),
            "Delivery block Item Desc": "",
            "Wafer Fab": d["fab"],
            "CSR Assigned": d["csr"],
        })
    df = pd.DataFrame(rows)
    return df.set_index(KEY)


def main():
    info: dict = {}
    live_keys: list = []

    for _ in range(INITIAL_ORDERS):
        spawn_order(DATES[0], info, live_keys)

    # ── 시연용 케이스 지정 (초기 풀에서 5개 키를 예약) ──────────────
    scripted_pool = random.sample(live_keys, 5)
    outlier_key = scripted_pool[0]
    repeat_keys = scripted_pool[1:3]
    oscillate_keys = scripted_pool[3:5]
    scripted_keys = set(scripted_pool)

    outlier_day = 15
    repeat_days = {repeat_keys[0]: [4, 11, 19], repeat_keys[1]: [6, 14, 23]}
    oscillate_days = {oscillate_keys[0]: [8, 17], oscillate_keys[1]: [10, 21]}
    oscillate_delta = {}

    snapshots = [(DATES[0], build_snapshot_df(live_keys, info))]

    for d in range(1, N_DAYS):
        current_date = DATES[d]
        scripted_moves_today = 0

        # 1) 이상값 점프 (+1500일, 1건)
        if d == outlier_day:
            info[outlier_key]["psd"] += timedelta(days=1500)
            scripted_moves_today += 1

        # 2) 3회 연속 지연 (2건)
        for key, days in repeat_days.items():
            if d in days:
                info[key]["psd"] += timedelta(days=random.randint(5, 20))
                scripted_moves_today += 1

        # 3) 지연 후 원복되는 진동 (2건)
        for key, days in oscillate_days.items():
            if d == days[0]:
                delta = random.randint(15, 30)
                oscillate_delta[key] = delta
                info[key]["psd"] += timedelta(days=delta)
                scripted_moves_today += 1
            elif d == days[1]:
                delta = oscillate_delta.get(key, 20)
                info[key]["psd"] -= timedelta(days=delta)
                scripted_moves_today += 1

        # 4) 하루 10~25건 랜덤 PSD 변경 (스크립트 키는 제외)
        daily_target = random.randint(10, 25)
        remaining = max(0, daily_target - scripted_moves_today)
        pool = [k for k in live_keys if k not in scripted_keys]
        pick_n = min(remaining, len(pool))
        for key in random.sample(pool, pick_n):
            info[key]["psd"] += timedelta(days=random_delta_days())

        # 5) 가끔 종결(출하 추정) 발생
        if random.random() < 0.5:
            closable = [k for k in live_keys if k not in scripted_keys]
            n_close = random.randint(1, 3)
            for key in random.sample(closable, min(n_close, len(closable))):
                live_keys.remove(key)
                del info[key]

        # 6) 가끔 신규 오더 유입 (풀 유지)
        if d % 3 == 0:
            for _ in range(random.randint(2, 4)):
                spawn_order(current_date, info, live_keys)

        snapshots.append((current_date, build_snapshot_df(live_keys, info)))

    # ── psd_core의 로직을 그대로 재사용해 diff → 로그 행 생성 ──────
    cum: dict = {}
    new_log_rows = []
    new_closed_rows = []

    for (date_a, df_a), (date_b, df_b) in zip(snapshots, snapshots[1:]):
        keys_a = set(df_a.index)
        keys_b = set(df_b.index)
        common = keys_a & keys_b
        closed = keys_a - keys_b

        for key in common:
            row_a = df_a.loc[key]
            row_b = df_b.loc[key]
            prev_psd = row_a["Projected Shipment Date"]
            new_psd = row_b["Projected Shipment Date"]
            if prev_psd == new_psd:
                continue

            state = cum.setdefault(key, {"count": 0, "first_psd": prev_psd})
            state["count"] += 1
            if state["count"] == 1:
                state["first_psd"] = prev_psd

            row = _build_log_row(date_b, key, row_a, row_b, state["count"], state["first_psd"])
            new_log_rows.append(row)

        for key in closed:
            row_a = df_a.loc[key]
            state = cum.get(key, {"count": 0, "first_psd": row_a["Projected Shipment Date"]})
            row = _build_closed_row(date_b, key, row_a, state["count"], state["first_psd"])
            new_closed_rows.append(row)

    # ── 사유 입력: 채워진 건 6 : 빈 건 4 비율 ───────────────────────
    for row in new_log_rows:
        if random.random() < 0.6:
            row["사유코드"] = random.choice(REASON_OPTIONS)
            row["사유확인일"] = row["감지일"]
            row["사유메모"] = random.choice(MEMO_SAMPLES) if random.random() < 0.5 else ""

    # 이상값 점프 건은 시연 취지상(원본 명세 사례) 사유를 비워둔다
    ok, oi, os_ = outlier_key
    for row in new_log_rows:
        if (row["오더번호"], row["라인"], row["스케줄라인"]) == (ok, oi, os_) and row["변동일수"] == 1500:
            row["사유코드"] = row["사유확인일"] = row["사유메모"] = ""

    log_out = pd.DataFrame(new_log_rows).reindex(columns=PSD_LOG_COLUMNS)
    closed_out = pd.DataFrame(new_closed_rows).reindex(columns=CLOSED_COLUMNS)

    log_out = log_out.sort_values(["감지일", "오더번호", "라인", "스케줄라인"]).reset_index(drop=True)
    if not closed_out.empty:
        closed_out = closed_out.sort_values(["종결일", "오더번호", "라인", "스케줄라인"]).reset_index(drop=True)

    DATA_DIR.mkdir(exist_ok=True)
    log_out.to_csv(PSD_LOG_PATH, index=False, encoding="utf-8-sig")
    closed_out.to_csv(CLOSED_PATH, index=False, encoding="utf-8-sig")

    filled = int((log_out["사유코드"] != "").sum())
    print(f"psd_log.csv 생성 완료: {len(log_out)}행 (사유 입력 {filled}건 / 미입력 {len(log_out) - filled}건)")
    print(f"closed.csv  생성 완료: {len(closed_out)}행")
    print(f"이상값 의심(변동일수>365) 후보: {(pd.to_numeric(log_out['변동일수'], errors='coerce') > 365).sum()}건")


if __name__ == "__main__":
    main()
