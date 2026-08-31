"""여러 스크립트(step2, 이후 Streamlit 앱)가 함께 쓰는 공통 로직.
원본 엑셀은 여기서도 읽기만 한다.
"""
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

FOLDER = Path(__file__).resolve().parent
DATA_DIR = FOLDER / "data"

COLS = [
    "Sales document", "Sales Document Item", "Schedule Line",
    "Projected Shipment Date", "Customer Requested Delivery Date",
    "On-Time Delivery date", "Backlog Qty", "Backlog Value",
    "Customer number (Heading)", "End customer (Heading)", "Material",
    "Late Code - Key", "Projected Ship Text", "Delivery block Item Desc",
    "Wafer Fab", "CSR Assigned",
]

KEY = ["Sales document", "Sales Document Item", "Schedule Line"]

FILENAME_RE = re.compile(r"FIN_BKLG_CS_(\d{4})-(\d{2})-(\d{2})\.xlsx$", re.IGNORECASE)
# 회사에서 SAP이 그대로 내려주는 원래 파일명 형식 (예: "FIN_BKLG_CS 082526.xlsx" = MMDDYY).
FILENAME_RE_MMDDYY = re.compile(r"FIN_BKLG_CS[ _](\d{2})(\d{2})(\d{2})\.xlsx$", re.IGNORECASE)
CREATED_DATE_COL = "Date on which the record was created"

PSD_LOG_COLUMNS = [
    "감지일", "오더번호", "라인", "스케줄라인", "고객", "최종고객", "부품", "수량", "금액",
    "이전PSD", "신규PSD", "변동일수", "방향", "고객요청일", "고객요청초과",
    "누적변경횟수", "최초PSD", "최초대비누적일수",
    "LateCode", "SAP사유텍스트", "Fab",
    "사유코드", "사유확인일", "사유메모", "고객통보",
]

CLOSED_COLUMNS = [
    "종결일", "오더번호", "라인", "스케줄라인", "고객", "부품", "수량",
    "마지막PSD", "최초PSD", "총슬립일수", "총변경횟수", "종결사유",
]

PSD_LOG_PATH = DATA_DIR / "psd_log.csv"
CLOSED_PATH = DATA_DIR / "closed.csv"


def parse_snapshot_filename_date(name: str) -> datetime | None:
    """파일명에서 날짜를 뽑는다. 표준 형식과 SAP 원래 형식(MMDDYY) 둘 다 시도한다.
    못 찾으면 None (호출한 쪽에서 엑셀 내용으로 추정해야 한다)."""
    m = FILENAME_RE.search(name)
    if m:
        yyyy, mm, dd = m.groups()
        return datetime(int(yyyy), int(mm), int(dd))
    m = FILENAME_RE_MMDDYY.search(name)
    if m:
        mm, dd, yy = m.groups()
        return datetime(2000 + int(yy), int(mm), int(dd))
    return None


def snapshot_date(path: Path) -> datetime:
    date = parse_snapshot_filename_date(path.name)
    if date is None:
        raise ValueError(f"파일명에서 날짜를 읽을 수 없습니다: {path.name}")
    return date


def guess_snapshot_date_from_content(file_like) -> datetime | None:
    """파일명으로 날짜를 못 찾을 때 쓰는 마지막 수단.
    'Date on which the record was created' 컬럼의 최댓값을 스냅샷 날짜로 추정한다."""
    try:
        df = pd.read_excel(file_like, sheet_name=0, usecols=[CREATED_DATE_COL])
    except ValueError:
        return None
    if df.empty:
        return None
    max_date = pd.to_datetime(df[CREATED_DATE_COL], errors="coerce").max()
    return None if pd.isna(max_date) else max_date.to_pydatetime()


def list_snapshots() -> list[Path]:
    return sorted(FOLDER.glob("FIN_BKLG_CS_*.xlsx"), key=snapshot_date)


def load_snapshot(path: Path) -> pd.DataFrame:
    """3개 키 조합을 인덱스로 삼아 반환한다. 중복이 있으면 즉시 중단한다."""
    df = pd.read_excel(path, sheet_name=0, usecols=COLS)
    dup = int(df.duplicated(subset=KEY).sum())
    assert dup == 0, f"{path.name}: 3개 키 조합 중복 {dup}건 발견 — 처리를 중단합니다."
    return df.set_index(KEY)


CONFIG_DEFAULTS = {
    "my_csr": None,
    "watch_folder": "",
    "outlier_days": 365,
    "large_top_percentile": 90,
}


def load_config() -> dict:
    path = FOLDER / "config.yaml"
    config = dict(CONFIG_DEFAULTS)
    if path.exists():
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        config.update(data)
    return config


def compute_flags(log_df: pd.DataFrame, config: dict) -> pd.DataFrame:
    """psd_log.csv 전체를 받아 명세서 5장의 배지 조건을 열로 덧붙인다.
    '반복 지연'·'진동'은 같은 키(오더+라인+스케줄라인)의 시간 순서를 봐야 해서
    로그 전체를 감지일 순으로 훑는다.
    """
    df = log_df.copy()

    delta = pd.to_numeric(df["변동일수"], errors="coerce")
    df["이상값의심"] = delta > config["outlier_days"]

    qty = pd.to_numeric(df["수량"], errors="coerce")
    value = pd.to_numeric(df["금액"], errors="coerce")
    q = config["large_top_percentile"] / 100
    qty_th = qty.quantile(q) if qty.notna().any() else None
    val_th = value.quantile(q) if value.notna().any() else None
    df["대형건"] = ((qty_th is not None) & (qty >= qty_th)) | ((val_th is not None) & (value >= val_th))

    df["반복지연"] = False
    df["진동"] = False

    for _, group in df.sort_values("감지일").groupby(["오더번호", "라인", "스케줄라인"]):
        prev_dir = None
        all_late_so_far = True
        for idx, r in group.iterrows():
            direction = r["방향"]
            if direction == "":
                continue
            if prev_dir is not None and direction != prev_dir:
                df.at[idx, "진동"] = True
            if direction != "지연":
                all_late_so_far = False
            cum = pd.to_numeric(r["누적변경횟수"], errors="coerce")
            if all_late_so_far and direction == "지연" and pd.notna(cum) and cum >= 2:
                df.at[idx, "반복지연"] = True
            prev_dir = direction

    return df


def load_existing(path: Path, columns: list[str]) -> pd.DataFrame:
    if path.exists():
        return pd.read_csv(path, encoding="utf-8-sig", dtype=str).fillna("")
    return pd.DataFrame(columns=columns)


def _fmt_date(d) -> str:
    return "" if pd.isna(d) else d.strftime("%Y-%m-%d")


def _build_log_row(date_b, key, row_a, row_b, cum_count, first_psd):
    prev_psd = row_a["Projected Shipment Date"]
    new_psd = row_b["Projected Shipment Date"]

    if pd.isna(new_psd) or pd.isna(first_psd):
        cum_delta = ""
    else:
        cum_delta = (new_psd - first_psd).days

    if pd.isna(prev_psd) or pd.isna(new_psd):
        delta_days = ""
        direction = ""
    else:
        delta_days = (new_psd - prev_psd).days
        direction = "지연" if delta_days > 0 else "단축"

    req_date = row_b["Customer Requested Delivery Date"]
    over_requested = "Y" if (pd.notna(new_psd) and pd.notna(req_date) and new_psd > req_date) else ""

    return {
        "감지일": date_b.strftime("%Y-%m-%d"),
        "오더번호": key[0], "라인": key[1], "스케줄라인": key[2],
        "고객": row_b["Customer number (Heading)"],
        "최종고객": row_b["End customer (Heading)"],
        "부품": row_b["Material"],
        "수량": row_b["Backlog Qty"],
        "금액": row_b["Backlog Value"],
        "이전PSD": _fmt_date(prev_psd),
        "신규PSD": _fmt_date(new_psd),
        "변동일수": delta_days,
        "방향": direction,
        "고객요청일": _fmt_date(req_date),
        "고객요청초과": over_requested,
        "누적변경횟수": cum_count,
        "최초PSD": _fmt_date(first_psd),
        "최초대비누적일수": cum_delta,
        "LateCode": row_b["Late Code - Key"],
        "SAP사유텍스트": row_b["Projected Ship Text"],
        "Fab": row_b["Wafer Fab"],
        "사유코드": "", "사유확인일": "", "사유메모": "", "고객통보": "",
    }


def _build_closed_row(date_b, key, row_a, total_count, first_psd):
    last_psd = row_a["Projected Shipment Date"]
    if pd.isna(last_psd) or pd.isna(first_psd):
        total_slip = ""
    else:
        total_slip = (last_psd - first_psd).days
    return {
        "종결일": date_b.strftime("%Y-%m-%d"),
        "오더번호": key[0], "라인": key[1], "스케줄라인": key[2],
        "고객": row_a["Customer number (Heading)"],
        "부품": row_a["Material"],
        "수량": row_a["Backlog Qty"],
        "마지막PSD": _fmt_date(last_psd),
        "최초PSD": _fmt_date(first_psd),
        "총슬립일수": total_slip,
        "총변경횟수": total_count,
        "종결사유": "출하추정",
    }


def build_log(files: list[Path] | None = None):
    """psd_log.csv / closed.csv를 누적 갱신한다.
    CLI(step2_build_log.py)와 Streamlit 앱(업로드 버튼) 양쪽에서 이 함수 하나를 같이 쓴다.
    반환값: (새로_추가된_변경행, 새로_추가된_종결행, 전체_변경행, 전체_종결행).
    스냅샷이 2개 미만이면 (0, 0, None, None)을 반환한다.
    """
    if files is None:
        files = list_snapshots()
    if len(files) < 2:
        return 0, 0, None, None

    DATA_DIR.mkdir(exist_ok=True)

    log_df = load_existing(PSD_LOG_PATH, PSD_LOG_COLUMNS)
    closed_df = load_existing(CLOSED_PATH, CLOSED_COLUMNS)

    existing_log_keys = set(zip(log_df.get("감지일", []), log_df.get("오더번호", []),
                                 log_df.get("라인", []), log_df.get("스케줄라인", [])))
    existing_closed_keys = set(zip(closed_df.get("종결일", []), closed_df.get("오더번호", []),
                                    closed_df.get("라인", []), closed_df.get("스케줄라인", [])))

    cum = {}
    if not log_df.empty:
        for _, r in log_df.sort_values("감지일").iterrows():
            k = (r["오더번호"], r["라인"], r["스케줄라인"])
            if k not in cum:
                fp = pd.to_datetime(r["최초PSD"]) if r["최초PSD"] else pd.NaT
                cum[k] = {"count": 0, "first_psd": fp}
            cum[k]["count"] += 1

    snapshots = [(snapshot_date(f), load_snapshot(f)) for f in files]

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
            same = (prev_psd == new_psd) or (pd.isna(prev_psd) and pd.isna(new_psd))
            if same:
                continue

            dkey = (date_b.strftime("%Y-%m-%d"), str(key[0]), str(key[1]), str(key[2]))
            if dkey in existing_log_keys:
                continue

            state = cum.setdefault(key, {"count": 0, "first_psd": prev_psd})
            state["count"] += 1
            if state["count"] == 1:
                state["first_psd"] = prev_psd

            row = _build_log_row(date_b, key, row_a, row_b, state["count"], state["first_psd"])
            new_log_rows.append(row)
            existing_log_keys.add(dkey)

        for key in closed:
            row_a = df_a.loc[key]
            dkey = (date_b.strftime("%Y-%m-%d"), str(key[0]), str(key[1]), str(key[2]))
            if dkey in existing_closed_keys:
                continue

            state = cum.get(key, {"count": 0, "first_psd": row_a["Projected Shipment Date"]})
            row = _build_closed_row(date_b, key, row_a, state["count"], state["first_psd"])
            new_closed_rows.append(row)
            existing_closed_keys.add(dkey)

    log_out = pd.concat([log_df, pd.DataFrame(new_log_rows)], ignore_index=True) if new_log_rows else log_df
    closed_out = pd.concat([closed_df, pd.DataFrame(new_closed_rows)], ignore_index=True) if new_closed_rows else closed_df

    log_out = log_out.reindex(columns=PSD_LOG_COLUMNS)
    closed_out = closed_out.reindex(columns=CLOSED_COLUMNS)

    log_out.to_csv(PSD_LOG_PATH, index=False, encoding="utf-8-sig")
    closed_out.to_csv(CLOSED_PATH, index=False, encoding="utf-8-sig")

    return len(new_log_rows), len(new_closed_rows), len(log_out), len(closed_out)
