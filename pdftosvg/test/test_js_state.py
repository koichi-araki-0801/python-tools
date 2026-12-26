"""画面の状態 (`resources/web/state.js`) を、実ブラウザ (Edge) で確かめる。

ページごとの件数とスキャンの判定はサーバの `state` が返し、画面はそれを写して持つ。
`window.st` が state.js、`window.st.S` が状態の本体。
"""

import pytest

pytestmark = pytest.mark.browser

# a.pdf (2 ページ) と b.pdf (3 ページ)。件数は通しのページ順で、`matches2` は
# [置換済み, 未置換]、`edits3` は [削除, 枠線, 文字追加]。
_SETUP = """
import('/state.js').then((m) => {
  window.st = m;
  window.apply = (over) => m.applyState({
    files: [{ name: "a.pdf", pages: 2 }, { name: "b.pdf", pages: 3 }],
    pages: [[0, 0], [0, 1], [1, 0], [1, 1], [1, 2]].map(
      ([fileIndex, pageInFile]) => ({ fileIndex, pageInFile })),
    total: 5,
    matches2: [[1, 0], [0, 0], [2, 1], [0, 1], [0, 0]],
    edits3: [[0, 0, 0], [1, 0, 0], [0, 0, 0], [0, 2, 1], [0, 0, 0]],
    scanned: [false, false, false, false, false],
    ...over,
  });
})
"""
_RESET = """
() => {
  apply({});
  Object.assign(st.S, {
    phase: 2, page: 0, filterFor: { 2: "matched", 3: "all" }, collapsed: {},
    expMode: "all", expFile: 0, expFormat: "svg", gray: false, grayOut: false, figCand: {}, figSel: {},
    tool: null, coverSel: null, borderSel: null, moveSel: null, dragMoved: false,
    dictCount: null,
  });
}
"""

_NONE = [[0, 0]] * 5  # 辞書に一致する語が無い


@pytest.fixture(scope="module")
def _loaded(edge_page):
    edge_page.evaluate(_SETUP)
    return edge_page


@pytest.fixture
def st(_loaded):
    _loaded.evaluate(_RESET)
    return _loaded


def _apply(st, **over):
    st.evaluate("(over) => apply(over)", over)


# ── サーバの state を写す ──


def test_applystate_keeps_counts_and_scanned_per_page(st):
    _apply(st, scanned=[True, False, False, False, False])
    assert st.evaluate("st.S.FILE_START") == [0, 2]
    assert st.evaluate("st.S.matches2[2]") == {"applied": 2, "pending": 1}
    want = {"removed": 0, "borders": 2, "covers": 1, "texts": 0, "turn": 0}
    assert st.evaluate("st.S.edits3[3]") == want
    assert st.evaluate("st.S.scanned") == [True, False, False, False, False]
    assert st.evaluate("st.S.parsed") == [True] * 5
    assert st.evaluate("st.S.svgCache") == {}


def test_applystate_drops_page_bound_state_only_when_page_list_changes(st):
    """ページの並びが変わったら、畳んだファイル・採用した図・表示中のページを捨てる。"""
    st.evaluate("""() => {
      st.S.collapsed['2:1'] = true;
      st.figSelOf(0).push({ x: 1, y: 1, w: 1, h: 1 });
      st.S.figCand['0:0'] = [];
      st.S.page = 4;
    }""")
    kept = "[st.S.collapsed, Object.keys(st.S.figSel), Object.keys(st.S.figCand), st.S.page]"
    _apply(st)
    assert st.evaluate(kept) == [{"2:1": True}, ["0:0"], ["0:0"], 4]
    _apply(
        st,
        files=[{"name": "a.pdf", "pages": 1}],
        pages=[{"fileIndex": 0, "pageInFile": 0}],
        total=1,
    )
    assert st.evaluate(kept) == [{}, [], [], 0]


def test_matchcount_editcount_and_totals(st):
    assert st.evaluate("[0,1,2,3,4].map(g => st.matchCount(g))") == [1, 0, 3, 1, 0]
    assert st.evaluate("[0,1,2,3,4].map(g => st.editCount(g))") == [0, 1, 0, 3, 0]
    assert st.evaluate("st.matchTotals()") == {
        "applied": 3,
        "pending": 2,
        "pages": 3,
        "scanned": 0,
    }
    assert st.evaluate("st.editTotals()") == {
        "pages": 2,
        "removed": 1,
        "borders": 2,
        "covers": 1,
        "texts": 0,
        "turned": 0,
    }


def test_scannedcountof_counts_per_file(st):
    _apply(st, scanned=[True, False, True, True, False])
    assert st.evaluate("[0, 1].map(fi => st.scannedCountOf(fi))") == [1, 2]
    assert st.evaluate("st.scannedTotal()") == 3


def test_blank_dictionary_lists_every_page_that_can_be_replaced(st):
    """用語が 0 件で置換も無い間だけ、絞り込みに関わらず全ページを出す。件数が不明の間は空とみなさない。"""
    _apply(st, matches2=_NONE, scanned=[True, False, False, False, False])
    want = {None: [], 0: [1, 2, 3, 4], 1: []}
    for count, pages in want.items():
        st.evaluate("(n) => { st.S.dictCount = n; }", count)
        assert st.evaluate("st.railPages(2)") == pages, count
    _apply(st)
    st.evaluate("() => { st.S.dictCount = 0; }")
    assert st.evaluate("st.dictIsBlank()") is False


def test_page_and_svg_keys(st):
    st.evaluate("() => { st.S.page = 2; }")
    assert st.evaluate("st.pkey()") == "1:0"
    assert st.evaluate("st.svgKeys(1, 2)") == ["1:2", "1:2:g"]
    assert st.evaluate("st.svgKey(1, 2)") == "1:2"
    st.evaluate("st.S.gray = true")
    assert st.evaluate("st.svgKey(1, 2)") == "1:2:g"


# ── 左の一覧と手順 2 で開くページ ──


@pytest.mark.parametrize(
    "phase, filter_, scanned, pages",
    [
        (2, "matched", 1, [0, 2, 3]),
        (2, "all", 1, [0, 2, 3, 4]),  # 手順 2 にスキャンのページは出さない
        (3, "all", 0, [0, 1, 2, 3, 4]),
        (3, "edited", 0, [1, 3]),
    ],
)
def test_railpages(st, phase, filter_, scanned, pages):
    _apply(st, scanned=[g == scanned for g in range(5)])
    st.evaluate("([phase, f]) => { st.S.filterFor[phase] = f; }", [phase, filter_])
    assert st.evaluate("(phase) => st.railPages(phase)", phase) == pages


def test_nextmatched_searches_ahead_then_wraps_and_skips_scanned(st):
    _apply(st, scanned=[False, False, True, False, False])
    assert st.evaluate("st.nextMatched(0)") == 3  # 2 は一致があるがスキャン
    assert st.evaluate("st.nextMatched(3)") == 0  # 末尾まで無ければ先頭から
    _apply(st, matches2=_NONE)
    assert st.evaluate("st.nextMatched(0)") == -1


@pytest.mark.parametrize(
    "scanned, matches2, page",
    [
        ([False] * 5, [[1, 0]] + _NONE[1:], 0),
        ([True] + [False] * 4, _NONE[:3] + [[1, 0], [0, 0]], 3),  # 一致がある最初
        ([True] + [False] * 4, _NONE, 1),  # 無ければ、スキャンでない最初
    ],
)
def test_firsteditablepage2(st, scanned, matches2, page):
    _apply(st, scanned=scanned, matches2=matches2)
    assert st.evaluate("st.firstEditablePage2()") == page


def test_landonphase2_moves_off_a_scanned_page_only(st):
    _apply(st, scanned=[True, True, False, True, False], matches2=_NONE[:4] + [[1, 0]])
    land = "(page) => { st.S.page = page; st.landOnPhase2(); return st.S.page; }"
    assert st.evaluate(land, 0) == 4
    assert st.evaluate(land, 2) == 2


# ── 手順の移り方 ──


@pytest.mark.parametrize(
    "gray, scanned, after_load, before_trim, before_export, allowed",
    [
        (False, [False] * 5, 2, 2, 3, [1, 2, 3, 4]),
        (False, [True] * 4 + [False], 2, 2, 3, [1, 2, 3, 4]),
        (False, [True] * 5, 3, 1, 3, [1, 3, 4]),  # 全部スキャンなら手順 2 を飛ばす
        (True, [False] * 5, 4, 2, 1, [1, 4]),
        (True, [True] * 5, 4, 1, 1, [1, 4]),
    ],
    ids=["normal", "one_text_page", "all_scanned", "gray", "gray_and_scanned"],
)
def test_phase_order(
    st, gray, scanned, after_load, before_trim, before_export, allowed
):
    _apply(st, scanned=scanned)
    st.evaluate("(gray) => { st.S.gray = gray; }", gray)
    assert st.evaluate("st.phaseAfterLoad()") == after_load
    assert st.evaluate("st.phaseBeforeTrim()") == before_trim
    assert st.evaluate("st.phaseBeforeExport()") == before_export
    assert st.evaluate("[1,2,3,4].filter(n => st.stepAllowed(n))") == allowed


def test_skipsphase2_is_false_with_no_pages(st):
    _apply(st, files=[], pages=[], total=0, matches2=[], edits3=[], scanned=[])
    assert st.evaluate("st.skipsPhase2()") is False


@pytest.mark.parametrize(
    "start, method, phase, page",
    [
        (2, "resetPhaseUi", 2, 4),
        (2, "advancePhase", 3, 0),
        (3, "advancePhase", 4, 4),
    ],
)
def test_leaving_a_phase_clears_selection_and_tool(st, start, method, phase, page):
    st.evaluate(
        """([start, method]) => {
          Object.assign(st.S, {
            phase: start, page: 4, moveSel: { elIds: [1] }, coverSel: 'c1',
            borderSel: 'b1', tool: 'cover', dragMoved: true,
          });
          st[method]();
        }""",
        [start, method],
    )
    assert st.evaluate("[st.S.phase, st.S.page]") == [phase, page]
    assert st.evaluate("[st.S.moveSel, st.S.dragMoved]") == [None, False]
    assert st.evaluate("[st.S.coverSel, st.S.borderSel, st.S.tool]") == [None] * 3


# ── 書き出す範囲と名前 ──


def test_export_range(st):
    parse = '(spec, max) => (spec === "1-2" ? [1, 2].filter((n) => n <= max) : [])'
    pages = f"""([mode, file, spec]) => {{
      Object.assign(st.S, {{ expMode: mode, expFile: file }});
      return st.exportPageList(spec, {parse}).map(p => [p.fileIndex, p.pageInFile]);
    }}"""
    every = [[0, 0], [0, 1], [1, 0], [1, 1], [1, 2]]
    assert st.evaluate(pages, ["all", 0, ""]) == every
    assert st.evaluate(pages, ["spec", 1, "1-2"]) == [[1, 0], [1, 1]]
    assert st.evaluate(pages, ["spec", 9, "1-2"]) == []  # 無いファイル
    assert st.evaluate(pages, ["unknown", 0, "1-2"]) == []
    st.evaluate("st.S.expMode = 'page'")
    assert st.evaluate("st.expCount('', () => [])") == 1


@pytest.mark.parametrize(
    "gray, files, name",
    [
        (False, [0, 0], "a_svg.zip"),
        (False, [0, 1], "svg_export.zip"),
        (True, [0, 0], "a_gray_svg.zip"),
        (True, [0, 1], "svg_export_gray.zip"),
    ],
)
def test_zip_name(st, gray, files, name):
    items = [{"fileIndex": f, "pageInFile": 0} for f in files]
    assert (
        st.evaluate("([items, gray]) => st.zipName(items, gray)", [items, gray]) == name
    )


def test_out_gray_names(st):
    """「グレースケールで書き出す」は手順 4 だけで効き、名前に `_gray` を挟む。"""
    items = [{"fileIndex": 0, "pageInFile": 0}] * 2
    names = (
        "() => [st.svgNameTail({fileIndex: 0, pageInFile: 0}), st.zipName(%s, st.outGray())]"
        % items
    )
    st.evaluate("st.S.grayOut = true; st.S.phase = 3")
    assert st.evaluate("st.outGray()") is False
    assert st.evaluate(names) == ["_p1", "a_svg.zip"]
    st.evaluate("st.S.phase = 4")
    assert st.evaluate("st.outGray()") is True
    assert st.evaluate(names) == ["_p1_gray", "a_gray_svg.zip"]
    st.evaluate("st.S.grayOut = false")
    assert st.evaluate("st.outGray()") is False
    assert st.evaluate(names) == ["_p1", "a_svg.zip"]


def test_pdf_jobs_group_by_file_keeping_order(st):
    clip = {"x": 1, "y": 2, "w": 3, "h": 4}
    items = [
        {"fileIndex": 1, "pageInFile": 2},
        {"fileIndex": 0, "pageInFile": 0},
        {"fileIndex": 1, "pageInFile": 0},
        {
            "fileIndex": 0,
            "pageInFile": 1,
            "clip": clip,
            "figIndex": 2,
            "grayscale": True,
        },
    ]
    assert st.evaluate("(items) => st.pdfJobs(items)", items) == [
        {"fileIndex": 1, "items": [{"pageInFile": 2}, {"pageInFile": 0}]},
        {
            "fileIndex": 0,
            "items": [
                {"pageInFile": 0},
                {"pageInFile": 1, "clip": clip, "figIndex": 2},
            ],
        },
    ]
    assert st.evaluate("st.pdfJobs([])") == []


@pytest.mark.parametrize(
    "sizes, chunks",
    [
        ([4, 4, 3, 2], {"chunks": [[4, 4], [3, 2]], "big": []}),
        # 1 つで上限を超える物は ZIP に入れられない
        ([1, 99, 1, 9], {"chunks": [[1, 1]], "big": [99, 9]}),
        ([], {"chunks": [], "big": []}),
    ],
)
def test_zip_chunks_stay_within_the_budget(st, sizes, chunks):
    assert st.evaluate("(a) => st.chunkBySize(a, (n) => n, 8)", sizes) == chunks


def test_export_format_is_svg_in_gray_mode_keeping_choice(st):
    st.evaluate("st.S.expFormat = 'pdf'")
    for gray, format_ in ((False, "pdf"), (True, "svg"), (False, "pdf")):
        st.evaluate("(gray) => { st.S.gray = gray; }", gray)
        assert st.evaluate("st.exportFormat()") == format_


# ── グレーモードの図 ──

_A = {"x": 1, "y": 2, "w": 3, "h": 4}
_B = {"x": 5, "y": 6, "w": 7, "h": 8}


def test_seed_fig_sel_adopts_candidates_only_once(st):
    # 候補が届く前に数えたり、取得中の印 (null) を置いたりしても、最初の 1 回とみなす
    assert st.evaluate("[st.figCount(), st.exportFigureList()]") == [0, []]
    st.evaluate("st.S.figCand['0:0'] = null")
    st.evaluate("(r) => st.seedFigSel(0, [r])", _A)
    assert st.evaluate("[st.figCount(), st.figSelOf(0)]") == [1, [_A]]
    # 利用者が外した後に取り直しても、勝手に戻さない
    st.evaluate("st.figSelOf(0).length = 0")
    st.evaluate("(r) => st.seedFigSel(0, [r])", _A)
    assert st.evaluate("st.figSelOf(0)") == []
    assert st.evaluate("st.S.figCand['0:0']") == [_A]


def test_seed_fig_sel_keeps_a_range_drawn_before_the_candidates(st):
    """候補が届く前に手で引いた範囲を、届いたときに消さない。"""
    st.evaluate("(r) => { st.figSelOf(0).push(r); }", _A)
    st.evaluate("(r) => st.seedFigSel(0, [r])", _B)
    assert st.evaluate("st.figSelOf(0)") == [_A, _B]


def test_seed_fig_sel_skips_a_candidate_already_drawn_by_hand(st):
    """同じ図を手で囲んであれば、候補は足さない (2 回書き出される)。"""
    st.evaluate("(r) => { st.figSelOf(0).push(r); }", _A)
    st.evaluate("(r) => st.seedFigSel(0, [r])", {**_A, "w": 3.2})
    assert st.evaluate("st.figSelOf(0)") == [_A]


def test_figure_lists(st):
    assert st.evaluate("st.adoptedFigures()") == []
    st.evaluate(
        "([a, b]) => { st.figSelOf(0).push(a); st.figSelOf(3).push(a, b); }", [_A, _B]
    )
    st.evaluate("st.S.gray = true")
    figures = [(0, 0, 1, _A), (1, 1, 1, _A), (1, 1, 2, _B)]
    exported = [
        {
            "fileIndex": f,
            "pageInFile": p,
            "clip": r,
            "figIndex": i,
            "grayscale": True,
        }
        for f, p, i, r in figures
    ]
    assert st.evaluate("st.exportFigureList()") == exported
    st.evaluate("() => { st.S.expMode = 'page'; st.S.page = 3; }")
    assert st.evaluate("st.exportFigureList()") == exported[1:]
    # 採用した図の一覧は、書き出す範囲に関係なく全ページ
    assert st.evaluate("st.adoptedFigures()") == [
        {"fileIndex": f, "pageInFile": p, "figIndex": i, "rect": r}
        for f, p, i, r in figures
    ]


# ── ページを少しずつ解析している間 ──


def _unparsed(st):
    """a.pdf (番号 7・1 ページ) と b.pdf (番号 9・3 ページ)。まだどのページも解析していない。"""
    pages = [(0, 0), (1, 0), (1, 1), (1, 2)]
    _apply(
        st,
        files=[
            {"name": "a.pdf", "pages": 1, "fileId": 7, "parsed": 0},
            {"name": "b.pdf", "pages": 3, "fileId": 9, "parsed": 0},
        ],
        pages=[{"fileIndex": f, "pageInFile": p} for f, p in pages],
        total=4,
        matches2=[[0, 0]] * 4,
        edits3=[[0, 0, 0]] * 4,
        scanned=[False] * 4,
        parsed=[False] * 4,
    )


def _parsed(st, file_id, *pages):
    """`parsePages` の応答を写す。`pages` は (ファイル内のページ, 件数, スキャンか)。"""
    res = {
        "fileId": file_id,
        "fileIndex": 0,  # 画面が古いとずれるので、使ってはいけない値
        "pages": [
            {
                "pageInFile": p,
                "matches2": matches2,
                "edits3": [0, 0, 0],
                "scanned": scanned,
                "moveBlocked": scanned,
            }
            for p, matches2, scanned in pages
        ],
    }
    st.evaluate("(res) => st.applyParsed(res)", res)


def test_apply_parsed_updates_only_given_pages(st):
    """応答はファイルの番号 (`fileId`) で当てはめる。

    `fileIndex` で当てはめると、サーバで先頭のファイルが外れた直後に、別のファイルへ書いてしまう。
    """
    _unparsed(st)
    assert st.evaluate("st.S.parsed") == [False] * 4
    assert st.evaluate("st.parseProgress()") == {"done": 0, "total": 4}
    st.evaluate("st.S.svgCache['1:2'] = { svg: 'x' }")

    _parsed(st, 9, (0, [1, 2], False), (1, [0, 0], True))
    assert st.evaluate("st.S.parsed") == [False, True, True, False]
    assert st.evaluate("st.S.matches2[1]") == {"applied": 1, "pending": 2}
    assert st.evaluate("st.S.scanned") == [False, False, True, False]
    assert st.evaluate("st.S.moveBlocked") == [False, False, True, False]
    assert st.evaluate("st.S.svgCache['1:2'].svg") == "x"
    assert st.evaluate("st.parseProgress()") == {"done": 2, "total": 4}

    _parsed(st, 5, (0, [1, 0], False))  # 知らないファイル
    assert st.evaluate("st.S.parsed") == [False, True, True, False]


@pytest.mark.parametrize(
    "scanned, phase",
    [
        ([False], 2),  # 文字のページが 1 つでもあれば、手順 2 が要る
        ([True], "wait"),  # 残りを見るまで決められない
        ([True, True, True], 3),
    ],
)
def test_phase_after_load_while_parsing(st, scanned, phase):
    _unparsed(st)
    _parsed(st, 7, (0, [0, 0], True))
    _parsed(st, 9, *[(p, [0, 0], flag) for p, flag in enumerate(scanned)])
    assert st.evaluate("st.phaseAfterLoad()") == phase


def test_turned_page_counts_once_and_drops_its_figures(st):
    """角度は件数に足さない。図の範囲は回す前の座標なので、向きが変わったページの分だけ捨てる。"""
    _apply(st, edits3=[[0, 0, 0, 0, 0]] * 5)
    st.evaluate("""() => { for (const pg of st.S.PAGES) {
        st.S.figCand[st.figKey(pg)] = [1]; st.S.figSel[st.figKey(pg)] = [1]; } }""")
    _apply(st, edits3=[[0] * 5, [0, 0, 0, 0, 270], [0] * 5, [0] * 5, [0] * 5])
    assert st.evaluate("[0, 1].map(g => st.editCount(g))") == [0, 1]
    totals = st.evaluate("st.editTotals()")
    assert (totals["pages"], totals["turned"]) == (1, 1)
    has = "[0, 1].map(g => st.figKey(st.S.PAGES[g]) in st.S.%s)"
    assert st.evaluate(has % "figCand") == st.evaluate(has % "figSel") == [True, False]


def test_sync_parsed_copies_pages_parsed_elsewhere(st):
    """表示のついでにサーバが解析したページは、件数ごと写す (表示中の SVG は捨てない)。"""
    _unparsed(st)
    st.evaluate("st.S.svgCache['0:0'] = { svg: 'x' }")
    st.evaluate("""st.syncParsed({
      files: st.S.FILES, pages: st.S.PAGES, total: 4,
      matches2: [[0, 0], [0, 0], [3, 1], [0, 0]],
      edits3: [[0, 0, 0], [0, 0, 0], [1, 0, 0], [0, 0, 0]],
      scanned: [false, false, false, false],
      moveBlocked: [false, false, true, false],
      parsed: [false, false, true, false],
    })""")
    assert st.evaluate("st.S.parsed") == [False, False, True, False]
    assert st.evaluate("st.S.matches2[2]") == {"applied": 3, "pending": 1}
    want = {"removed": 1, "borders": 0, "covers": 0, "texts": 0, "turn": 0}
    assert st.evaluate("st.S.edits3[2]") == want
    assert st.evaluate("st.S.moveBlocked[2]") is True
    assert st.evaluate("st.S.svgCache['0:0'].svg") == "x"
