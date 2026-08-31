"""'오늘' 탭 (요약 지표 + 카드 리스트, 읽기 전용) + '전체 이력' 탭 (통합 검색).

- data/psd_log.csv, data/closed.csv만 읽는다. 원본 엑셀은 건드리지 않는다.
- 이 폴더는 공개 배포용 데모 버전이다. 실제 회사 데이터는 전혀 들어있지 않으며,
  data/*.csv는 make_demo_data.py가 생성한 합성 데이터다.
"""
from datetime import datetime

import pandas as pd
import streamlit as st

from psd_core import (
    CLOSED_COLUMNS,
    CLOSED_PATH,
    DATA_DIR,
    FOLDER,
    PSD_LOG_COLUMNS,
    PSD_LOG_PATH,
    build_log,
    compute_flags,
    guess_snapshot_date_from_content,
    list_snapshots,
    load_config,
    parse_snapshot_filename_date,
)

# 명세서 6장의 기본 사유 목록. 나중에 config.yaml이 생기면 거기서 읽어오도록 바꾼다.
REASON_OPTIONS = [
    "웨이퍼 지연", "Allocation", "수율 이슈", "테스트·품질 홀드",
    "고객 요청 연기", "Credit block", "수출·통관", "입력 오류 추정", "기타",
]

# (컬럼명, 배지 라벨, 배지 색, 이 값이 있으면 배지를 켠다고 판단하는 함수)
FLAG_DEFS = [
    ("이상값의심", "이상값 의심", "#c98a1f", lambda r: bool(r["이상값의심"])),
    ("고객요청초과", "고객요청일 초과", "#c94f7c", lambda r: r["고객요청초과"] == "Y"),
    ("반복지연", "반복 지연", "#c94141", lambda r: bool(r["반복지연"])),
    ("진동", "진동", "#c98a1f", lambda r: bool(r["진동"])),
    ("대형건", "대형 건", "#767676", lambda r: bool(r["대형건"])),
]

st.set_page_config(page_title="PSD Tracker · Demo", layout="wide")


def get_secret(key: str, default=None):
    """secrets.toml이 없는 로컬 환경에서도 에러 없이 그냥 default를 돌려준다."""
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default


def require_login():
    """인터넷에 배포했을 때만 의미가 있다. secrets에 app_password가 없으면(=로컬 실행) 그냥 통과."""
    pw_secret = get_secret("app_password")
    if not pw_secret:
        return
    if st.session_state.get("authed"):
        return

    st.title("PSD Tracker · Demo")
    st.text_input("비밀번호", type="password", key="login_pw")
    if st.button("입장"):
        if st.session_state.get("login_pw") == pw_secret:
            st.session_state["authed"] = True
            st.rerun()
        else:
            st.error("비밀번호가 틀렸습니다.")
    st.stop()


@st.cache_data
def load_csv(path, columns):
    if path.exists():
        return pd.read_csv(path, encoding="utf-8-sig", dtype=str).fillna("")
    return pd.DataFrame(columns=columns)


@st.cache_data
def load_flagged_log(path, columns, config):
    df = load_csv(path, columns)
    if df.empty:
        return df
    return compute_flags(df, config)


def save_reason(date_val: str, order: str, line: str, sched: str, code: str, memo: str) -> bool:
    """사용자가 카드에서 입력한 사유를 psd_log.csv의 해당 행에만 기록한다."""
    df = pd.read_csv(PSD_LOG_PATH, encoding="utf-8-sig", dtype=str).fillna("")
    mask = (
        (df["감지일"] == date_val)
        & (df["오더번호"] == order)
        & (df["라인"] == line)
        & (df["스케줄라인"] == sched)
    )
    if not mask.any():
        return False
    df.loc[mask, "사유코드"] = code
    df.loc[mask, "사유메모"] = memo
    df.loc[mask, "사유확인일"] = datetime.now().strftime("%Y-%m-%d")
    df.to_csv(PSD_LOG_PATH, index=False, encoding="utf-8-sig")
    return True


def is_reason_missing(row) -> bool:
    return row["LateCode"] in ("", "#") and row["사유코드"] == ""


def fmt_days(value) -> str:
    n = pd.to_numeric(value, errors="coerce")
    return "" if pd.isna(n) else f"{abs(int(n))}일"


def fmt_signed_days(value) -> str:
    n = pd.to_numeric(value, errors="coerce")
    if pd.isna(n):
        return ""
    n = int(n)
    return f"+{n}일" if n >= 0 else f"{n}일"


@st.dialog("오더 타임라인", width="large")
def show_timeline(order: str, line: str, sched: str, log_df: pd.DataFrame):
    key_df = log_df[
        (log_df["오더번호"] == order) & (log_df["라인"] == line) & (log_df["스케줄라인"] == sched)
    ].sort_values("감지일")

    if key_df.empty:
        st.write("이 오더의 변경 이력이 없습니다.")
        return

    first, last = key_df.iloc[0], key_df.iloc[-1]
    st.markdown(f"**{order}-{line}-{sched}**  ·  {first['고객'] or '(고객명 없음)'}  ·  {last['수량']}개")
    st.caption(f"최초 PSD: {first['최초PSD'] or first['이전PSD'] or '알 수 없음'}")
    st.divider()

    for _, r in key_df.iterrows():
        st.markdown(f"`{r['감지일']}`  {r['이전PSD']} → **{r['신규PSD']}**  ({r['방향']} {fmt_days(r['변동일수'])})")
        render_flag_badges(r)
        if r["사유코드"]:
            st.caption(f"✓ {r['사유코드']} · {r['사유확인일']} 확인" + (f" · {r['사유메모']}" if r["사유메모"] else ""))
        else:
            st.caption("⚠ 사유 미입력")

    st.divider()
    cum = last["누적변경횟수"] or "0"
    st.markdown(f"**누적 {cum}회 변경 · 최초 대비 {fmt_signed_days(last['최초대비누적일수'])}**")


def render_flag_badges(row):
    chips = []
    for col, label, color, check in FLAG_DEFS:
        try:
            active = check(row)
        except KeyError:
            active = False
        if active:
            chips.append(
                f'<span style="background:{color};color:#fff;border-radius:10px;'
                f'padding:1px 8px;font-size:11px;margin-right:4px;white-space:nowrap;">{label}</span>'
            )
    if chips:
        st.markdown(" ".join(chips), unsafe_allow_html=True)


def render_change_card(row, scope: str = "card", full_log: pd.DataFrame | None = None):
    # scope: 같은 행이 '오늘'/'전체 이력' 탭에 동시에 나타날 수 있어서
    # 위젯 key가 겹치지 않도록 호출한 탭 이름을 섞어 넣는다.
    key_id = f"{scope}|{row['감지일']}|{row['오더번호']}|{row['라인']}|{row['스케줄라인']}"
    already_filled = bool(row["사유코드"])

    with st.container(border=True):
        left, right = st.columns([3, 2])
        with left:
            dir_emoji = "🔴" if row["방향"] == "지연" else "🟢"
            st.markdown(f"**{row['오더번호']}-{row['라인']}**&nbsp;&nbsp;{dir_emoji} {row['방향']} {fmt_days(row['변동일수'])}")
            render_flag_badges(row)
            st.caption(f"{row['고객'] or '(고객명 없음)'} · {row['수량']}개")
            st.markdown(f"{row['이전PSD']} → **{row['신규PSD']}**")
        with right:
            late_code = row["LateCode"] if row["LateCode"] not in ("", "#") else ""
            ship_text = row["SAP사유텍스트"] if row["SAP사유텍스트"] not in ("", "#") else ""
            sap_display = " / ".join(x for x in [late_code, ship_text] if x) or "없음"
            st.caption(f"SAP 사유: {sap_display}")
            if already_filled:
                st.success(f"✓ {row['사유코드']} · {row['사유확인일']}")
            elif is_reason_missing(row):
                st.warning("사유 미입력")

            if full_log is not None and st.button(
                "🕒 타임라인 보기", key=f"timeline_{key_id}", use_container_width=True
            ):
                show_timeline(row["오더번호"], row["라인"], row["스케줄라인"], full_log)

        if not already_filled:
            st.divider()
            with st.form(key=f"form_{key_id}", border=False):
                c1, c2, c3 = st.columns([2, 3, 1])
                with c1:
                    code = st.selectbox(
                        "사유", REASON_OPTIONS, key=f"code_{key_id}", label_visibility="collapsed"
                    )
                with c2:
                    memo = st.text_input(
                        "메모", key=f"memo_{key_id}", placeholder="메모 (선택)", label_visibility="collapsed"
                    )
                with c3:
                    submitted = st.form_submit_button("저장", use_container_width=True)
                if submitted:
                    save_reason(row["감지일"], row["오더번호"], row["라인"], row["스케줄라인"], code, memo)
                    load_csv.clear()
                    load_flagged_log.clear()
                    st.rerun()


def render_closed_card(row):
    with st.container(border=True):
        st.markdown(f"**{row['오더번호']}-{row['라인']}**")
        st.caption(f"{row['고객'] or '(고객명 없음)'} · {row['수량']}개")
        st.markdown(f"{row.get('최초PSD', '')} → **{row['마지막PSD']}**")
        slip = row.get("총슬립일수", "")
        cnt = row.get("총변경횟수", "")
        extra = " · ".join(x for x in [f"총슬립 {fmt_signed_days(slip)}" if slip != "" else "", f"변경 {cnt}회" if cnt != "" else ""] if x)
        if extra:
            st.caption(extra)
        st.caption(f"종결일: {row.get('종결일', '')} · 종결사유: {row['종결사유'] or '(없음)'}")


def export_button(df: pd.DataFrame, filename: str, key: str):
    if df.empty:
        return
    csv_bytes = df.to_csv(index=False).encode("utf-8-sig")
    st.download_button(
        "⬇ 현재 목록 CSV로 내보내기",
        data=csv_bytes,
        file_name=filename,
        mime="text/csv",
        key=key,
    )


def matches_search(row, term: str) -> bool:
    haystack = f"{row['오더번호']}-{row['라인']} {row['고객']} {row['최종고객']} {row['부품']} {row['사유메모']}".lower()
    return term in haystack


MAX_SEARCH_RESULTS = 50

PERIOD_OPTIONS = ["최근 7일", "최근 30일", "최근 90일", "전체", "직접 지정"]
FLAG_FILTER_OPTIONS = ["반복 지연", "진동", "이상값 의심", "고객요청일 초과"]
FLAG_FILTER_TO_COLUMN = {
    "반복 지연": "반복지연",
    "진동": "진동",
    "이상값 의심": "이상값의심",
    "고객요청일 초과": None,  # 고객요청초과 컬럼은 'Y' 문자열이라 별도 처리
}
SORT_OPTIONS = ["감지일", "변동일수", "누적변경횟수", "최초대비누적일수"]


def render_history_tab(log_df: pd.DataFrame):
    st.caption(f"누적 변경 이력 전체 ({len(log_df)}행) 대상")
    term = st.text_input(
        "통합 검색",
        placeholder="예: 700005  /  700005-10  /  Aurora Systems  /  웨이퍼",
        label_visibility="collapsed",
    ).strip().lower()

    row1 = st.columns([1.3, 1, 1.4, 1.6, 1.6])
    with row1[0]:
        period = st.selectbox("기간", PERIOD_OPTIONS, index=0)
    with row1[1]:
        directions = st.multiselect("방향", ["지연", "단축"], default=["지연", "단축"])
    with row1[2]:
        reason_choices = ["전체", "입력 완료", "미입력"] + sorted(
            c for c in log_df["사유코드"].unique() if c
        )
        reason_filter = st.selectbox("사유", reason_choices, index=0)
    with row1[3]:
        flag_filter = st.multiselect("플래그", FLAG_FILTER_OPTIONS)
    with row1[4]:
        customers = sorted(c for c in log_df["고객"].unique() if c)
        customer_filter = st.multiselect("고객", customers)

    date_range = None
    if period == "직접 지정":
        min_d = pd.to_datetime(log_df["감지일"]).min()
        max_d = pd.to_datetime(log_df["감지일"]).max()
        date_range = st.date_input("기간 직접 지정", value=(min_d, max_d), min_value=min_d, max_value=max_d)

    row2 = st.columns([1.2, 1])
    with row2[0]:
        sort_key = st.selectbox("정렬 기준", SORT_OPTIONS, index=0)
    with row2[1]:
        sort_desc = st.checkbox("내림차순(큰 값/최신 먼저)", value=True)

    df = log_df.copy()

    today = pd.to_datetime(df["감지일"]).max()
    if period == "최근 7일":
        df = df[pd.to_datetime(df["감지일"]) >= today - pd.Timedelta(days=6)]
    elif period == "최근 30일":
        df = df[pd.to_datetime(df["감지일"]) >= today - pd.Timedelta(days=29)]
    elif period == "최근 90일":
        df = df[pd.to_datetime(df["감지일"]) >= today - pd.Timedelta(days=89)]
    elif period == "직접 지정" and isinstance(date_range, tuple) and len(date_range) == 2:
        start, end = pd.Timestamp(date_range[0]), pd.Timestamp(date_range[1])
        d = pd.to_datetime(df["감지일"])
        df = df[(d >= start) & (d <= end)]
    # "전체"는 필터 없음

    if directions:
        df = df[df["방향"].isin(directions)]

    if reason_filter == "입력 완료":
        df = df[df["사유코드"] != ""]
    elif reason_filter == "미입력":
        df = df[df["사유코드"] == ""]
    elif reason_filter != "전체":
        df = df[df["사유코드"] == reason_filter]

    if flag_filter:
        mask = pd.Series(False, index=df.index)
        for label in flag_filter:
            if label == "고객요청일 초과":
                mask |= df["고객요청초과"] == "Y"
            else:
                mask |= df[FLAG_FILTER_TO_COLUMN[label]]
        df = df[mask]

    if customer_filter:
        df = df[df["고객"].isin(customer_filter)]

    if term:
        df = df[df.apply(matches_search, axis=1, term=term)]

    if sort_key in ("변동일수", "누적변경횟수", "최초대비누적일수"):
        df = df.copy()
        df["_sortval"] = pd.to_numeric(df[sort_key], errors="coerce")
        df = df.sort_values("_sortval", ascending=not sort_desc)
    else:
        df = df.sort_values(sort_key, ascending=not sort_desc)

    st.divider()
    st.caption(f"결과 {len(df)}건")
    if df.empty:
        st.write("조건에 맞는 결과가 없습니다.")
        return

    export_button(df.drop(columns=["_sortval"], errors="ignore"), "psd_history_export.csv", key="export_hist")

    if len(df) > MAX_SEARCH_RESULTS:
        st.caption(f"상위 {MAX_SEARCH_RESULTS}건만 표시합니다. 검색어·필터를 더 좁히면 나머지도 볼 수 있습니다.")

    for _, row in df.head(MAX_SEARCH_RESULTS).iterrows():
        render_change_card(row, scope="hist", full_log=log_df)


def render_today_tab(log_df: pd.DataFrame, closed_df: pd.DataFrame):
    today = log_df["감지일"].max()
    st.caption(f"오늘 기준 (최근 감지일): {today}")

    today_changes = log_df[log_df["감지일"] == today].copy()
    today_closed = closed_df[closed_df["종결일"] == today].copy() if not closed_df.empty else closed_df

    late = today_changes[today_changes["방향"] == "지연"]
    short = today_changes[today_changes["방향"] == "단축"]
    reason_missing = today_changes[today_changes.apply(is_reason_missing, axis=1)]

    counts = {
        "지연": len(late),
        "단축": len(short),
        "출하완료": len(today_closed),
        "사유미입력": len(reason_missing),
    }

    if "filter" not in st.session_state:
        st.session_state.filter = "전체"

    cols = st.columns(4)
    for c, label in zip(cols, counts.keys()):
        with c:
            if st.button(f"{label} · {counts[label]}건", use_container_width=True):
                st.session_state.filter = label

    if st.session_state.filter != "전체":
        st.button("필터 해제 (전체 보기)", on_click=lambda: st.session_state.update(filter="전체"))

    st.divider()

    if st.session_state.filter == "출하완료":
        if today_closed.empty:
            st.write("오늘 종결된 건이 없습니다.")
        else:
            for _, row in today_closed.iterrows():
                render_closed_card(row)
        return

    show_df = {
        "지연": late,
        "단축": short,
        "사유미입력": reason_missing,
    }.get(st.session_state.filter, today_changes)

    show_df = show_df.copy()
    show_df["_absdays"] = pd.to_numeric(show_df["변동일수"], errors="coerce").abs()
    show_df["_rank"] = show_df["방향"].map({"지연": 0, "단축": 1}).fillna(2)
    show_df = show_df.sort_values(["_rank", "_absdays"], ascending=[True, False])

    if show_df.empty:
        st.write("해당하는 카드가 없습니다.")
    else:
        for _, row in show_df.iterrows():
            render_change_card(row, scope="today", full_log=log_df)


def render_closed_tab(closed_df: pd.DataFrame):
    st.caption(f"종결(출하 추정 등) 누적 {len(closed_df)}행 대상")

    if closed_df.empty:
        st.write("아직 종결된 건이 없습니다.")
        return

    term = st.text_input(
        "통합 검색 ",
        placeholder="예: 오더번호 / 고객명 / 부품번호 / 종결사유",
        label_visibility="collapsed",
        key="closed_search",
    ).strip().lower()

    row1 = st.columns([1.3, 1.6, 1.6])
    with row1[0]:
        period = st.selectbox("기간", PERIOD_OPTIONS, index=3, key="closed_period")  # 기본 '전체'
    with row1[1]:
        reason_choices = ["전체"] + sorted(c for c in closed_df["종결사유"].unique() if c)
        reason_filter = st.selectbox("종결사유", reason_choices, index=0, key="closed_reason")
    with row1[2]:
        customers = sorted(c for c in closed_df["고객"].unique() if c)
        customer_filter = st.multiselect("고객", customers, key="closed_customer")

    date_range = None
    if period == "직접 지정":
        min_d = pd.to_datetime(closed_df["종결일"]).min()
        max_d = pd.to_datetime(closed_df["종결일"]).max()
        date_range = st.date_input(
            "기간 직접 지정", value=(min_d, max_d), min_value=min_d, max_value=max_d, key="closed_daterange"
        )

    row2 = st.columns([1.2, 1])
    with row2[0]:
        sort_key = st.selectbox(
            "정렬 기준", ["총슬립일수", "종결일", "총변경횟수"], index=0, key="closed_sort"
        )
    with row2[1]:
        sort_desc = st.checkbox("내림차순(오래 끈 것 먼저)", value=True, key="closed_sort_desc")

    df = closed_df.copy()

    today = pd.to_datetime(df["종결일"]).max()
    if period == "최근 7일":
        df = df[pd.to_datetime(df["종결일"]) >= today - pd.Timedelta(days=6)]
    elif period == "최근 30일":
        df = df[pd.to_datetime(df["종결일"]) >= today - pd.Timedelta(days=29)]
    elif period == "최근 90일":
        df = df[pd.to_datetime(df["종결일"]) >= today - pd.Timedelta(days=89)]
    elif period == "직접 지정" and isinstance(date_range, tuple) and len(date_range) == 2:
        start, end = pd.Timestamp(date_range[0]), pd.Timestamp(date_range[1])
        d = pd.to_datetime(df["종결일"])
        df = df[(d >= start) & (d <= end)]

    if reason_filter != "전체":
        df = df[df["종결사유"] == reason_filter]

    if customer_filter:
        df = df[df["고객"].isin(customer_filter)]

    if term:
        def matches_closed(row):
            hay = f"{row['오더번호']}-{row['라인']} {row['고객']} {row['부품']} {row['종결사유']}".lower()
            return term in hay
        df = df[df.apply(matches_closed, axis=1)]

    df = df.copy()
    df["_sortval"] = pd.to_numeric(df[sort_key], errors="coerce")
    df = df.sort_values("_sortval", ascending=not sort_desc)

    st.divider()
    st.caption(f"결과 {len(df)}건")
    if df.empty:
        st.write("조건에 맞는 결과가 없습니다.")
        return

    export_button(df.drop(columns=["_sortval"], errors="ignore"), "psd_closed_export.csv", key="export_closed")

    if len(df) > MAX_SEARCH_RESULTS:
        st.caption(f"상위 {MAX_SEARCH_RESULTS}건만 표시합니다. 검색어·필터를 더 좁히면 나머지도 볼 수 있습니다.")

    for _, row in df.head(MAX_SEARCH_RESULTS).iterrows():
        render_closed_card(row)


def render_stats_tab(log_df: pd.DataFrame):
    st.caption("누적 데이터가 쌓일수록 의미가 커집니다. 지금은 초기 데이터라 그래프가 단조로울 수 있습니다.")

    missing = int(log_df.apply(is_reason_missing, axis=1).sum())
    total = len(log_df)
    rate = (missing / total * 100) if total else 0
    st.metric("사유 미입력률", f"{rate:.1f}%", help=f"미입력 {missing}건 / 전체 {total}건")

    st.divider()
    st.subheader("사유코드별 건수")
    reason_display = log_df["사유코드"].replace("", "(미입력)")
    st.bar_chart(reason_display.value_counts())

    st.divider()
    st.subheader("고객별 평균 지연일수 (상위 10, 지연 건만)")
    late_df = log_df[log_df["방향"] == "지연"].copy()
    late_df["변동일수_num"] = pd.to_numeric(late_df["변동일수"], errors="coerce")
    avg_delay = (
        late_df.groupby("고객")["변동일수_num"].mean().sort_values(ascending=False).head(10)
    )
    if avg_delay.empty:
        st.write("데이터가 없습니다.")
    else:
        st.bar_chart(avg_delay)

    st.subheader("고객별 변경 횟수 (상위 10)")
    change_count = log_df.groupby("고객").size().sort_values(ascending=False).head(10)
    st.bar_chart(change_count)

    st.divider()
    st.subheader("월별 지연 건수 추이")
    if late_df.empty:
        st.write("데이터가 없습니다.")
    else:
        late_df["월"] = pd.to_datetime(late_df["감지일"]).dt.strftime("%Y-%m")
        monthly = late_df.groupby("월").size()
        st.line_chart(monthly)


def render_data_sidebar():
    """인터넷 배포 환경은 재시작되면 로컬 파일이 사라질 수 있어서,
    터미널 없이 브라우저에서 업로드→갱신, 백업→복원까지 끝낼 수 있게 하는 패널."""
    with st.sidebar:
        st.header("데이터 관리")
        st.caption("배포 환경은 재시작되면 파일이 사라질 수 있습니다. 끝나면 아래에서 CSV를 백업해두세요.")
        st.caption("⚠ 데모 환경입니다. 업로드해도 실제 SAP 파일 형식(컬럼명)이 아니면 처리되지 않습니다.")

        uploaded = st.file_uploader(
            "엑셀 스냅샷 업로드 (여러 개 선택 가능)", type="xlsx", accept_multiple_files=True, key="snap_upload"
        )
        if uploaded and st.button("업로드한 파일 저장 + 이력 갱신", use_container_width=True):
            saved, skipped = [], []
            for uf in uploaded:
                date = parse_snapshot_filename_date(uf.name)
                if date is None:
                    date = guess_snapshot_date_from_content(uf)
                    uf.seek(0)
                if date is None:
                    skipped.append(uf.name)
                    continue
                target = FOLDER / f"FIN_BKLG_CS_{date:%Y-%m-%d}.xlsx"
                with open(target, "wb") as f:
                    f.write(uf.getbuffer())
                saved.append(target.name)

            if skipped:
                st.warning(f"날짜를 알 수 없어 건너뛴 파일: {', '.join(skipped)}")

            if saved:
                new_log, new_closed, total_log, total_closed = build_log()
                load_csv.clear()
                load_flagged_log.clear()
                if total_log is None:
                    st.info(f"{len(saved)}개 저장했지만, 비교하려면 스냅샷이 2개 이상 필요합니다.")
                else:
                    st.success(f"저장 {len(saved)}개 · 변경 {new_log}행 · 종결 {new_closed}행 추가 (전체 {total_log}행)")
                st.rerun()

        st.divider()
        st.subheader("백업 / 복원")
        if PSD_LOG_PATH.exists():
            st.download_button(
                "psd_log.csv 전체 백업", data=PSD_LOG_PATH.read_bytes(),
                file_name="psd_log_backup.csv", mime="text/csv", key="backup_log",
                use_container_width=True,
            )
        if CLOSED_PATH.exists():
            st.download_button(
                "closed.csv 전체 백업", data=CLOSED_PATH.read_bytes(),
                file_name="closed_backup.csv", mime="text/csv", key="backup_closed",
                use_container_width=True,
            )

        restore_target = st.selectbox("복원할 대상", ["psd_log.csv", "closed.csv"], key="restore_target")
        restore = st.file_uploader("백업 CSV 파일 선택", type="csv", key="restore_upload")
        if restore is not None and st.button("복원 실행", use_container_width=True):
            target = PSD_LOG_PATH if restore_target == "psd_log.csv" else CLOSED_PATH
            DATA_DIR.mkdir(exist_ok=True)
            with open(target, "wb") as f:
                f.write(restore.getbuffer())
            load_csv.clear()
            load_flagged_log.clear()
            st.success(f"{target.name} 복원 완료")
            st.rerun()


def main():
    st.warning(
        "🔶 **데모 데이터입니다 (실제 데이터 아님)** — 고객명·오더번호·부품번호 등 모든 값은 "
        "`make_demo_data.py`가 무작위로 생성한 합성 데이터입니다.",
        icon="⚠️",
    )

    require_login()
    render_data_sidebar()

    config = load_config()
    log_df = load_flagged_log(PSD_LOG_PATH, PSD_LOG_COLUMNS, config)
    closed_df = load_csv(CLOSED_PATH, CLOSED_COLUMNS)

    st.title("PSD Tracker · Demo")

    if log_df.empty:
        st.info("데이터가 아직 없습니다. 터미널에서 `python make_demo_data.py`를 먼저 실행해주세요.")
        return

    tab_today, tab_history, tab_closed, tab_stats = st.tabs(["오늘", "전체 이력", "종결", "통계"])
    with tab_today:
        render_today_tab(log_df, closed_df)
    with tab_history:
        render_history_tab(log_df)
    with tab_closed:
        render_closed_tab(closed_df)
    with tab_stats:
        render_stats_tab(log_df)


if __name__ == "__main__":
    main()
