"""마감 추출 — 2026년 11월 gses.snu.ac.kr 실제 공지 문구 기반."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from gses_bot.deadlines import (
    Deadline,
    diff_deadlines,
    extract_deadlines,
    fmt_dday,
    fmt_deadline,
    gcal_url,
    upcoming,
)
from gses_bot.utils import KST


def one(text: str, reference: date = date(2026, 11, 2), title: str = "") -> tuple[str, str]:
    (deadline,) = extract_deadlines(text, reference, title)
    return fmt_deadline(deadline), deadline.label


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "1. 논문 프로포절 신청서 제출: 2026. 11. 27.(금), 17:00 PM까지",
            ("11.27 (금) 17:00", "논문 프로포절 신청서 제출"),
        ),
        ("- 사유서 제출일: 2026.12.4(금), 17:00까지", ("12.04 (금) 17:00", "사유서 제출일")),
        (
            "1. 논문원고 및 유사도 검사지 제출: 2026년 12월 03일(목) 오전 08:59시까지",
            ("12.03 (목) 08:59", "논문원고 및 유사도 검사지 제출"),
        ),
        (
            "3. 프로포절 발표자료 제출: 2026. 12. 14.(월) 08:59 AM까지",
            ("12.14 (월) 08:59", "프로포절 발표자료 제출"),
        ),
        ("‧ 논문원고제출 : 11월 7일(토) (17:00까지)", ("11.07 (토) 17:00", "논문원고제출")),
        (
            "Deadline: Thursday, November 5, 2026, at 6:00 p.m. (KST)",
            ("11.05 (목) 18:00", "Deadline"),
        ),
        (
            "- Submission deadline: ~ December 4, 2026 (Fri), 17:00",
            ("12.04 (금) 17:00", "Submission deadline"),
        ),
        ("나. 공모 기간: 2026. 11. 2.(월) ~ 2026. 11. 29.(일)", ("11.29 (일)", "공모 기간")),
        ("다. 수강 기간: 2026. 9. 1.(화) ~ 11. 30.(월) 연장", ("11.30 (월)", "수강 기간")),
        ("2) 박사 : 2026. 1. 4.(월) 17시 [기한 엄수] 행정실 제출", ("01.04 (월) 17:00", "박사")),
    ],
)
def test_real_deadline_lines(line, expected):
    assert one(line, reference=date(2026, 10, 1)) == expected


def test_year_typo_is_fixed_by_weekday():
    """'2026. 1. 4.(월)' — 2026-01-04 는 일요일, 2027-01-04 가 월요일."""
    (deadline,) = extract_deadlines("2) 박사 : 2026. 1. 4.(월) 17시 행정실 제출", date(2026, 9, 12))
    assert deadline.at == datetime(2027, 1, 4, 17, 0, tzinfo=KST)


def test_unverifiable_weekday_is_dropped():
    """'November 16 (Fri)' 는 어느 해와도 요일이 맞지 않음 (실제로는 October 16 의 오타)."""
    assert (
        extract_deadlines(
            "Online Application: October 7 (Wed) ~ November 16 (Fri)", date(2026, 9, 1)
        )
        == []
    )


@pytest.mark.parametrize(
    "line",
    [
        "3. 최종심사 발표일: 2026년 12월 9일(수)",
        "4. 프로포절 발표: 2026. 12. 16.(수) 오전 (상세 시각은 추후 공지)",
        "가. 통제 일시: 2026. 11. 26.(목) 6:00 ~ 11. 27.(금) 18:00",
        "일시: 2026. 11. 04.(수) 15:00~17:00",
        "가. 일 시 : 2026. 11. 21.(수), 면접 시작 시간 20분 전까지",
        "마. 운영기간: 2026. 11. 23.(월) ~ 2027. 01. 22.(금)",
        "- 공모전 설명회 개최(선택 참여): 2026. 11. 10.(화) 14:00",
        "(GPT Killer는 2026.12.1.자로 이용 지원이 종료됨)",
        "☎ 문의 02-880-5669 (2026-2 학기)",
    ],
)
def test_events_and_noise_are_not_deadlines(line):
    assert extract_deadlines(line, date(2026, 10, 1)) == []


def test_past_dates_are_ignored():
    assert extract_deadlines("신청서 제출: 2026. 9. 28.(월) 17:00까지", date(2026, 11, 2)) == []


def test_same_date_merges_to_strongest_label_and_keeps_time():
    text = (
        "★ 프로포절 신청서 제출일 11. 27.(금) 17:00 로 변경\n"
        "1. 논문 프로포절 신청서 제출: 2026. 11. 27.(금), 17:00 PM까지\n"
        "Submission: November 27 (Fri), 2026"
    )
    (deadline,) = extract_deadlines(text, date(2026, 11, 2))
    assert deadline.label == "논문 프로포절 신청서 제출"
    assert deadline.has_time and deadline.at.hour == 17


def test_table_rows_use_section_heading_and_row_cell():
    """표 형식 공지(동계 계절수업 수강료 납부)는 날짜만 있는 행이 이어짐."""
    text = "\n".join(
        [
            "가. 수강료 및 납부기간",
            "구분",
            "납부 및 고지서 출력기간",
            "비고",
            "1차",
            "2026. 11. 18.(수) ~ 11. 23.(월)",
            "(이론과목) 40,500원",
            "○ 미납 시 자동 취소되며",
            "2차(최종)",
            "2026. 11. 26.(목) ~ 11. 27.(금)",
            "※ 최종 폐강(수납인원 20명 미만): 2026. 12. 8.(화)",
            "다. 환불기간 및 환불액",
            "수강 취소 기간",
            "환불 금액",
            "비고",
            "2026. 12. 11.(금) ~ 2026. 12. 21.(월)",
            "수강료 전액 환불",
            "2026. 12. 22.(화) ~ 2027. 1. 1.(금)",
            "수강료 3분의 2 환불",
        ]
    )
    found = [(fmt_deadline(d), d.label) for d in extract_deadlines(text, date(2026, 11, 5))]
    assert found == [
        ("11.23 (월)", "수강료 및 납부기간 · 1차"),
        ("11.27 (금)", "수강료 및 납부기간 · 2차(최종)"),
    ]


def test_title_deadline_with_tilde():
    (deadline,) = extract_deadlines("", date(2026, 11, 2), "2027 장학생 신청 안내(~11/20)")
    assert fmt_deadline(deadline) == "11.20 (금)"


def test_round_trip_and_days_left():
    deadline = Deadline(at=datetime(2026, 11, 27, 17, 0, tzinfo=KST), label="신청", has_time=True)
    assert Deadline.from_dict(deadline.to_dict()) == deadline
    assert Deadline.from_dict({"at": "garbage"}) is None
    now = datetime(2026, 11, 26, 9, 7, tzinfo=KST)
    assert deadline.days_left(now) == 1
    assert upcoming([deadline], now) == [deadline]
    assert upcoming([deadline], datetime(2026, 11, 27, 18, 0, tzinfo=KST)) == []


@pytest.mark.parametrize(("days", "text"), [(0, "오늘 마감"), (1, "내일 마감"), (5, "D-5")])
def test_fmt_dday(days, text):
    assert fmt_dday(days) == text


def _d(month: int, day: int, label: str, hour: int = 17) -> Deadline:
    return Deadline(datetime(2026, month, day, hour, 0, tzinfo=KST), label, True)


def test_diff_detects_moves_and_additions_only():
    now = datetime(2026, 11, 5, 9, 0, tzinfo=KST)
    old = [_d(11, 27, "신청서 제출"), _d(12, 4, "사유서 제출"), _d(11, 1, "지난 마감")]
    new = [_d(12, 1, "신청서 제출"), _d(12, 4, "사유서 제출"), _d(12, 9, "원고 제출")]
    assert diff_deadlines(old, new, now) == [
        (_d(11, 27, "신청서 제출"), _d(12, 1, "신청서 제출")),
        (None, _d(12, 9, "원고 제출")),
    ]
    assert diff_deadlines(new, new, now) == []
    assert diff_deadlines(old, [_d(12, 4, "사유서 제출")], now) == []  # 사라지기만 하면 알리지 않음
    assert diff_deadlines([], [_d(11, 1, "지난 것")], now) == []


def test_gcal_url_timed_and_all_day():
    from urllib.parse import parse_qs, urlparse

    timed = parse_qs(urlparse(gcal_url("공지", _d(11, 27, "신청"), "https://x/1")).query)
    assert timed["dates"] == ["20261127T163000/20261127T170000"]
    assert timed["ctz"] == ["Asia/Seoul"]
    assert timed["text"] == ["[마감] 신청 — 공지"]
    assert timed["details"] == ["원문: https://x/1"]
    all_day = Deadline(datetime(2026, 11, 29, 23, 59, tzinfo=KST), "", False)
    query = parse_qs(urlparse(gcal_url("공모전", all_day, "https://x/2")).query)
    assert query["dates"] == ["20261129/20261130"]
    assert query["text"] == ["[마감] 공모전"]


REF = date(2026, 10, 26)


@pytest.mark.parametrize(
    ("title", "body"),
    [
        (
            "2027학년도 경영대학 수시모집 입학전형에 따른 건물 통제 안내",
            "1. 통제일시\n가. 일반전형: 2026. 11. 26.(목) ~ 11. 27.(금) 15:00까지",
        ),
        (
            "교육협력동 지붕 설치공사에 따른 차량 진출입 안내",
            "공사 기간: 2026. 11. 2.(월) ~ 12. 16.(수)",
        ),
        (
            "2026학년도 2학기 셔틀버스 추가 증차 운행 안내",
            "운행: 2026. 11. 2.(월) ~ 12. 21.(월) (3~5분)",
        ),
        ("AUA Conference 참가 안내", "2. 기간: 2026. 12. 4. (금) ~ 12. 5.(토)"),
        ("2026 가을 축제 안내", "1) 기간: 2026. 11. 16.(월) ~ 11. 18.(수) [3일간]"),
    ],
)
def test_operating_and_event_periods_are_not_deadlines(title, body):
    assert extract_deadlines(body, REF, title) == []


def test_strong_word_survives_in_restricted_and_event_posts():
    found = extract_deadlines(
        "출입 신청: 2026. 11. 20.(금)까지", REF, "입학전형에 따른 건물 통제 안내"
    )
    assert [d.at.date() for d in found] == [date(2026, 11, 20)]
    found = extract_deadlines("나. 제출기한: 2026. 10. 30.(금)", REF, "AUA Conference 참가 안내")
    assert [d.at.date() for d in found] == [date(2026, 10, 30)]


def test_time_range_uses_end_time():
    found = extract_deadlines("접수: 2026. 11. 20.(금) 09:00 ~ 18:00까지", REF)
    assert (found[0].at.hour, found[0].at.minute) == (18, 0)


def test_refund_schedule_is_not_a_deadline_unless_applying():
    """환불 일정표(이 날짜까지 취소하면 얼마 환불)는 알림 대상이 아님 (#6304)."""
    rows = "다. 환불기간 및 환불액\n2026. 12. 11.(금) ~ 2026. 12. 21.(월)\n수강료 전액 환불"
    assert extract_deadlines(rows, date(2026, 11, 5)) == []
    apply = extract_deadlines("환불 신청: 2026. 12. 4.(금)까지", date(2026, 11, 5))
    assert [d.at.date() for d in apply] == [date(2026, 12, 4)]


def test_label_drops_urls():
    found = extract_deadlines(
        "신청 ｜ https://forms.gle/AbC (2026년 8월 31일 (월) 16:00 까지)", date(2026, 8, 20)
    )
    assert [d.label for d in found] == ["신청"]


# ---------------------------------------------------------------------- v2.8: 2026-12 실데이터 감사 (120건)
def _dl(text: str, ref: date, title: str = "") -> list[tuple[str, str]]:
    return [(d.at.strftime("%m-%d %H:%M"), d.label) for d in extract_deadlines(text, ref, title)]


def test_unicode_tilde_range():
    """'∼'(U+223C) 도 물결로 (#5928)."""
    found = _dl("나. 신청기간: 2026. 2. 12.(목) ∼ 4. 3.(금) 23:59까지", date(2026, 2, 10))
    assert found == [("04-03 23:59", "신청기간")]


def test_contract_and_term_periods_are_not_deadlines():
    """#6341 '3. 계약기간' 아래 '2027. 2. 1. ~ 2027. 8. 31.' — 근무 기간이지 마감이 아님."""
    text = "3. 계약기간\n- 2027. 2. 1. ~ 2027. 8. 31. (7개월 계약, 성과에 따라 재계약 가능)"
    assert _dl(text, date(2026, 12, 3)) == []
    assert _dl("가. 근무기간: 2027. 3. 1. ~ 2028. 2. 28.", date(2026, 12, 3)) == []
    # 강한 마감 단어가 앞에 있으면 유지
    assert _dl("서류 제출: 2026. 12. 10.(목)까지 (계약기간 1년)", date(2026, 12, 3))


def test_holiday_exclusion_notes_are_not_deadlines():
    ref = date(2024, 10, 2)
    text = (
        "※서류 방문 제출 가능 일시: 위의 기간 내, 공휴일(10.9.(수), 토요일/일요일) 및 점심시간 제외"
    )
    assert _dl(text, ref) == []
    assert _dl("※10.9.(월) (공휴일) 방문제출 불가", date(2023, 10, 2)) == []


def test_english_range_with_comma_before_weekday():
    """#6294 'Nov 04, (Wed.), 09:00 a.m. ~ Nov 18 (Wed.), 17:00' — 시작일은 마감이 아님."""
    line = (
        "1. Submission of the Application Form for the Dissertation Proposal: "
        "Nov 04, (Wed.), 09:00 a.m. ~ Nov 18 (Wed.), 17:00 p.m"
    )
    assert [at for at, _ in _dl(line, date(2026, 10, 30))] == ["11-18 17:00"]


def test_table_rows_named_by_previous_cells():
    """#6255 표가 '행 이름 / 날짜' 로 풀린 수강신청 일정."""
    text = "\n".join(
        [
            "가. 일정",
            "예비 수강신청",
            "2026. 10. 20.(화) ∼ 10. 23.(금)",
            "수강신청",
            "2026. 10. 27.(화) ∼ 11. 3.(화)",
        ]
    )
    found = _dl(text, date(2026, 10, 15))
    assert [at for at, _ in found] == ["10-23 23:59", "11-03 23:59"]
    assert found[0][1].endswith("예비 수강신청")


def test_body_line_wins_over_title_as_label():
    """같은 날짜가 제목과 본문에 다 있으면 본문 줄이 라벨 (#5401)."""
    found = _dl(
        "가. 지원서 접수 (인터넷): 2024. 10. 7.(월) ~ 10. 11.(금) 17:00",
        date(2024, 10, 2),
        "2025학년도 환경대학원 전기모집 안내 (2024.10.7.(월) ~ 10.11.(금) 17:00)",
    )
    assert found == [("10-11 17:00", "지원서 접수 (인터넷)")]


@pytest.mark.parametrize(
    "line",
    [
        # AI대학원 snuai-76: 시작일 ('…부터 확인')
        "다만, 예정된 시일보다 기한이 조금 더 소요될 것으로 생각되어, "
        "2026. 12. 14.(월)부터 확인하여 주시면 감사하겠습니다.",
        # AI대학원 snuai-74: 연기되어 더는 유효하지 않은 기존 일정
        "이에 따라 기존에 안내된 입학지원서 접수 및 지원서류 제출 일정"
        "(2026. 12. 7.(월) 10:00 ~ 12. 11.(금) 17:00)을 부득이하게 연기합니다.",
    ],
)
def test_start_dates_and_superseded_schedules_are_not_deadlines(line):
    assert extract_deadlines(line, date(2026, 12, 4)) == []


def test_postponed_schedule_keeps_the_new_date():
    found = extract_deadlines(
        "서류 제출 기한 변경: 기존 2026. 12. 11.(금) → 2026. 12. 18.(금) 17:00까지로 연기",
        date(2026, 12, 4),
    )
    assert "12.18 (금) 17:00" in [fmt_deadline(d) for d in found]
    # '부터 … 까지' 는 끝 날짜만
    assert one("신청 기간: 2026. 12. 7.(월)부터 12. 11.(금)까지", date(2026, 12, 4))[0] == (
        "12.11 (금)"
    )


ROUNDS = """❍ 신청서 제출기간
- 1차 : 2026. 12. 21.(월) ~ 2026. 12. 28.(월) 18시
- 2차 : 2027. 1. 8.(금) ~ 2027. 1. 15.(금) 18시"""
SURVEY = """가. 조사기간: 2026. 10. 29.(목) ~ 11. 5.(목)
연장: 2026.10.29.(목)~11.12.(목)"""


@pytest.mark.parametrize(
    ("text", "title", "expected"),
    [
        # 끝 날짜의 요일이 틀린 기간 (#6347, snuai-78)
        ("사진 교체: 2027. 1. 18.(월) ~ 1. 22.(수)", "", [("01.22 (금)", "사진 교체")]),
        ("Submission: October 7, 2026 (Wed) ~ November 16 (Fri)", "", []),
        # '1차' 만으로는 무엇의 마감인지 알 수 없음 (#6350)
        (
            ROUNDS,
            "",
            [
                ("12.28 (월) 18:00", "신청서 제출기간 · 1차"),
                ("01.15 (금) 18:00", "신청서 제출기간 · 2차"),
            ],
        ),
        ("1. 기 간: 2026. 12. 11.(금) ~ 12. 28.(월)", "", [("12.28 (월)", "")]),
        ("학기 간 교류 신청: 12. 28.(월)까지", "", [("12.28 (월)", "학기 간 교류 신청")]),
        # 작은따옴표 없는 두 자리 연도 (gsai-18615)
        ("(27.1.4까지 저소득증빙서류 제출 필요)", "", [("01.04 (월)", "저소득증빙서류 제출 필요")]),
        ("신청기간: 26.12.19(토) ~ 27.1.20(수)", "", [("01.20 (수)", "신청기간")]),
        ("21. 12. 28.(월) 18:00까지 서류 제출", "", [("12.28 (월) 18:00", "서류 제출")]),
        ("v26.12.5 제출 양식", "", []),
        # 기간 연장 줄 (gsai-18568) — 제목의 옛 날짜도 되살리지 않음
        (SURVEY, "", [("11.12 (목)", "조사기간")]),
        (SURVEY, "수강소감 조사(~11/5)", [("11.12 (목)", "조사기간")]),
        # 라벨은 제목보다 본문
        ("7. 마감일: 2026. 12. 31.(목)", "장학 신청(~12/31)", [("12.31 (목)", "마감일")]),
        # 끝 날짜가 없는 기간의 시작일은 마감이 아님
        ("신청기간: 2027. 1. 26.(화) 9시~", "", []),
        ("서류 접수: 2026. 12. 28.(월) ~ 채용 시까지", "", []),
        ("제출기한: 2026. 12. 28.(월) ~17:00까지", "", [("12.28 (월) 17:00", "제출기한")]),
        ("서류 접수: 2026. 12. 28.(월) 오후 2시 ~ 5시", "", [("12.28 (월) 17:00", "서류 접수")]),
        ("신청기한: 2026. 12. 28.(월) ~ 자정까지", "", [("12.28 (월)", "신청기한")]),
        ("접수: 2026. 12. 28.(월) 18:00 ~ 09:00", "", [("12.28 (월) 18:00", "접수")]),
        # 라벨은 본문, 시각은 더 확실한 제목
        (
            "제출서류 원본 확인: 2026. 12. 28.(월) 14:00",
            "장학생 모집 (~12/28 17:00)",
            [("12.28 (월) 17:00", "제출서류 원본 확인")],
        ),
        # 콜론이 붙은 소제목 아래의 '1차' 에 앞 항목 이름이 붙지 않음
        (
            "1. 지원자격\n- 재학생\n2. 접수기간 :\n- 1차: 2026. 12. 28.(월)까지",
            "",
            [("12.28 (월)", "접수기간 · 1차")],
        ),
        ("연구방문기간: 2027. 1. 1.(금) ~ 2027. 6. 30.(수)", "", []),
        ("방문 접수기간: 2027. 1. 5.(화)까지", "", [("01.05 (화)", "방문 접수기간")]),
    ],
)
def test_wording_seen_in_december_notices(text, title, expected):
    reference = date(2026, 10, 29) if text == SURVEY else date(2026, 12, 14)
    if text.startswith("Submission"):
        reference = date(2026, 10, 1)
    found = extract_deadlines(text, reference, title)
    assert [(fmt_deadline(d), d.label) for d in found] == expected


def test_long_heading_keeps_row_names():
    body = (
        "2. 2027학년도 1학기 대학원 연구생 등록 신청 및 등록금 납부 일정\n"
        "1차 신청\n2027. 1. 4.(월) ~ 2027. 1. 8.(금)\n"
        "2차 신청\n2027. 1. 18.(월) ~ 2027. 1. 22.(금)\n"
    )
    labels = [d.label for d in extract_deadlines(body, date(2026, 12, 20), "연구생 등록 안내")]
    assert [label.rsplit(" · ", 1)[1] for label in labels] == ["1차 신청", "2차 신청"]
    assert all(len(label) <= 40 for label in labels)


def test_label_cut_leaves_no_dangling_bracket_or_cell_marker():
    body = (
        "- 영어권 국가 소재 대학(원) 졸업(예정자)의 영어성적 면제 인정 여부는(면제 국가 확인) "
        "2026. 9. 23.(수)까지 환경대학원 행정실에 문의해야 함\n"
        "| 사전 접수기간\n2026. 10. 14.(수) ~ 2026. 10. 22.(목)\n"
    )
    labels = [d.label for d in extract_deadlines(body, date(2026, 9, 1), "모집 안내")]
    assert labels == [
        "영어권 국가 소재 대학(원) 졸업(예정자)의 영어성적 면제 인정 여부",
        "사전 접수기간",
    ]


ROUND_TABLE = """가. 일정
수강신청
2026. 10. 27.(화) ~ 11. 3.(화)
수업료 납부
(1차)
2026. 11. 16.(월) ~ 11. 23.(월)
(최종)
2026. 11. 26.(목) ~ 11. 27.(금)"""
INTERVIEW_ROUNDS = """□ 심층구술면접(석사/석박통합과정): 면접 및 구술고사 종료 후 진행
○ 일시: 총 2라운드(각 라운드 마감까지 지도의사 확인서 제출)
- 1차: 2026. 10. 30.(금) 19:00 ~ 2026. 11. 2.(월) 16:00까지
- 2차: 2026. 11. 2.(월) 17:00 ~ 2026. 11. 4.(수) 16:00까지"""
SHARED_DAY = """- 논문심사료 납부기간 : 2026. 10. 21.(수) 09:00 ~ 11. 3.(화) 17:00
※소속학과와 다른 학위종별 신청: 2026. 11. 3.(화) 17:00까지 사유서 별도 제출"""


@pytest.mark.parametrize(
    ("text", "title", "expected"),
    [
        (
            ROUND_TABLE,
            "",
            [
                ("11.03 (화)", "수강신청"),
                ("11.23 (월)", "수업료 납부 (1차)"),
                ("11.27 (금)", "수업료 납부 (최종)"),
            ],
        ),
        # 소제목에 '면접' 이 있어도 '제출' 항목 아래의 '…까지' 는 마감 (snuai-72)
        (
            INTERVIEW_ROUNDS,
            "",
            [
                ("11.02 (월) 16:00", "심층구술면접(석사/석박통합과정) · 1차"),
                ("11.04 (수) 16:00", "심층구술면접(석사/석박통합과정) · 2차"),
            ],
        ),
        (SHARED_DAY, "", [("11.03 (화) 17:00", "논문심사료 납부기간")]),  # #6213
        # 지원받는 기간은 마감이 아니지만, 짧은 '지원기간' 은 신청 기간 (#6224)
        ("지원기간\n2026. 11. 1. ~ 2027. 2. 28.", "국제공동연구 지원 안내", []),
        ("지원기간: 2026. 10. 21.(수) ~ 11. 6.(금)", "", [("11.06 (금)", "지원기간")]),
        ("지원서류는 2026. 12. 15.(화) 17:00까지 제출", "", [("12.15 (화) 17:00", "지원서류")]),
        ("접수 기간: 공고시 ~ 2026. 12. 11.(금)", "", [("12.11 (금)", "접수 기간")]),
        ("| 사전 접수기간\n2026. 10. 14.(수) ~ 10. 22.(목)", "", [("10.22 (목)", "사전 접수기간")]),
        # 제목은 알림에 함께 나오므로 라벨로 되풀이하지 않음
        ("", "글로벌 장학생 선발 안내(~12/22)", [("12.22 (화)", "")]),
        ("제출기한: 2026. 12. 7.(월) 5시까지", "", [("12.07 (월) 17:00", "제출기한")]),
        ("제출기한: 2026. 12. 7.(월) 오전 5시까지", "", [("12.07 (월) 05:00", "제출기한")]),
    ],
)
def test_labels_and_deadlines_from_the_full_corpus(text, title, expected):
    found = extract_deadlines(text, date(2026, 10, 14), title)
    assert [(fmt_deadline(d), d.label) for d in found] == expected


def test_unlabelled_deadline_move_is_a_move_not_an_addition():
    now = datetime(2026, 12, 20, tzinfo=KST)
    old = Deadline(datetime(2026, 12, 28, 23, 59, tzinfo=KST), "", False)
    new = Deadline(datetime(2026, 12, 31, 23, 59, tzinfo=KST), "", False)
    other = Deadline(datetime(2027, 1, 5, 23, 59, tzinfo=KST), "", False)
    assert diff_deadlines([old], [new], now) == [(old, new)]
    assert diff_deadlines([old], [new, other], now) == [(None, new), (None, other)]


SIBLINGS = "1. 대상: 재학생\n2. 기간: 2027. 1. 4.(월) ~ 1. 15.(금)\n3. 장소: 온라인"
TWO_FUNDS = """1. 교내장학금
가. 대상: 재학생
나. 신청기간: 2027. 1. 4.(월) ~ 1. 8.(금)
2. 교외장학금
가. 대상: 신입생
나. 신청기간: 2027. 1. 11.(월) ~ 1. 15.(금)"""


@pytest.mark.parametrize(
    ("text", "title", "expected"),
    [
        # 연도도 요일도 없는 짧은 표기는 '까지' 앞에서만 (gsai-18683)
        ("", "성적평가방법 선택제 신청 안내(1/7까지)", [("01.07 (목)", "")]),
        ("", "소속 변경 신청 안내(1차)_1.18까지", [("01.18 (월)", "")]),
        ("신청서 제출: 12/31 오후 6시까지", "", [("12.31 (목) 18:00", "신청서 제출")]),
        ("강의 1/7까지 신청", "", [("01.07 (목)", "강의")]),
        ("평점 3.5까지 신청 가능", "", []),
        ("성적평가방법 변경 신청은 수업일수 1/2까지 가능", "", []),
        ("수료학점의 1/2까지 인정하며 신청서를 제출", "", []),
        # '~ 1/2 point' 는 분수, '~1/8 선착순' 은 마감
        ("신청 기간: 12. 22.(화) ~ 1/2 point of class days", "", []),
        ("", "겨울 워크숍 참가자 모집(~1/8 선착순)", [("01.08 (금)", "")]),
        # 기준일은 마감이 아니지만 '18:00(KST) 기준' 은 마감 시각
        ("임기시작일(2027. 2. 10.) 기준 서류 제출", "", []),
        ("접수 마감: 2027. 1. 15.(금) 18:00(KST) 기준", "", [("01.15 (금) 18:00", "접수 마감")]),
        # 라벨이 겹치거나 비면 '감싸는' 소제목으로 구별 (옆 항목 '대상' 이 아님)
        (SIBLINGS, "영어강좌 수강신청 안내", [("01.15 (금)", "")]),
        (
            TWO_FUNDS,
            "",
            [("01.08 (금)", "교내장학금 · 신청기간"), ("01.15 (금)", "교외장학금 · 신청기간")],
        ),
        (
            "Ⅰ 등록〔재학생, 복학생〕\n1. 기간: 2027. 2. 19.(금) ~ 2027. 2. 25.(목)",
            "",
            [("02.25 (목)", "등록")],
        ),
        # 환불 안내의 메뉴 이름에 든 '신청' (gsai-18607)
        ("- 개강 전(12. 24.까지): mySNU > 계절학기 > 환불신청에서", "", []),
        ("환불 신청: 2026. 12. 24.(목)까지", "", [("12.24 (목)", "환불 신청")]),
    ],
)
def test_short_dates_and_headings(text, title, expected):
    found = extract_deadlines(text, date(2026, 12, 22), title)
    assert [(fmt_deadline(d), d.label) for d in found] == expected
