"""Wave 28.11a — Universal verification postures, rubrics, anti-slop, forensics,
prose math, pure-stdlib document auditor and voice distiller.

Hermetic: temp dirs only, zero LLM/network calls, zero third-party document libs.
"""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from _kit import load

postures = load("_oracles.postures")
rubric_gen = load("_oracles.rubric_gen")
anti_slop = load("_oracles.anti_slop")
forensics = load("_oracles.forensics")
prose_math = load("_oracles.prose_math")
doc_auditor = load("_oracles.doc_file_auditor")
builtins = load("_oracles.builtins")
voice = load("_spaces.voice_distiller")


# ---------------------------------------------------------------------------
# fixture builders (100% stdlib: zipfile + hand-written OOXML)
# ---------------------------------------------------------------------------
def _write_zip(path: Path, parts: dict[str, str | bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            zf.writestr(name, data)
    return path


XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _xc(ref: str, value=None, *, t: str = "", f: str = "") -> str:
    attrs = f' r="{ref}"'
    if t:
        attrs += f' t="{t}"'
    inner = ""
    if f:
        inner += f"<f>{f}</f>"
    if t == "inlineStr" and value is not None:
        inner += f"<is><t>{escape(str(value))}</t></is>"
    elif value is not None:
        inner += f"<v>{value}</v>"
    return f"<c{attrs}>{inner}</c>"


def _xlsx(path: Path, rows: list[list[str]], *, extra_cells: str = "") -> Path:
    row_xml = []
    for idx, cells in enumerate(rows, 1):
        row_xml.append(f'<row r="{idx}">' + "".join(cells) + "</row>")
    sheet = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<worksheet xmlns="{XLSX_NS}"><sheetData>'
        + "".join(row_xml)
        + extra_cells
        + "</sheetData></worksheet>"
    )
    return _write_zip(path, {
        "xl/workbook.xml": f'<workbook xmlns="{XLSX_NS}"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/worksheets/sheet1.xml": sheet,
        "xl/sharedStrings.xml": f'<sst xmlns="{XLSX_NS}"/>',
    })


def _xlsx_clean(path: Path) -> Path:
    return _xlsx(path, [
        [
            _xc("A1", "Metric", t="inlineStr"), _xc("B1", "Q1", t="inlineStr"),
            _xc("C1", "Q2", t="inlineStr"), _xc("D1", "Total", t="inlineStr"),
        ],
        [
            _xc("A2", "Revenue", t="inlineStr"), _xc("B2", "10"),
            _xc("C2", "15"), _xc("D2", "25", f="SUM(B2:C2)"),
        ],
        [
            _xc("A3", "Cost", t="inlineStr"), _xc("B3", "4"),
            _xc("C3", "6"), _xc("D3", "10", f="SUM(B3:C3)"),
        ],
    ])


DOCX_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx_p(text: str, style: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f'<w:p>{ppr}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>'


def _docx_table(rows: list[list[str]]) -> str:
    grid = "<w:tblGrid>" + "<w:gridCol/>" * max(1, len(rows[0]) if rows else 1) + "</w:tblGrid>"
    body = []
    for row in rows:
        cells = "".join(
            f"<w:tc><w:tcPr/><w:p><w:r><w:t>{escape(str(c))}</w:t></w:r></w:p></w:tc>" for c in row
        )
        body.append(f"<w:tr>{cells}</w:tr>")
    return "<w:tbl>" + grid + "".join(body) + "</w:tbl>"


def _docx(path: Path, body_xml: str) -> Path:
    document = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{DOCX_NS}"><w:body>{body_xml}</w:body></w:document>'
    )
    return _write_zip(path, {"word/document.xml": document})


PPTX_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PPTX_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def _pptx_slide(texts: list[str], *, bullets: bool = False) -> str:
    paras = []
    for idx, text in enumerate(texts):
        ppr = '<a:pPr><a:buChar char="•"/></a:pPr>' if bullets and idx > 0 else ""
        paras.append(f"<a:p>{ppr}<a:r><a:t>{escape(text)}</a:t></a:r></a:p>")
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<p:sld xmlns:a="{PPTX_A}" xmlns:p="{PPTX_P}"><p:cSld><p:spTree>'
        f"<p:sp><p:txBody>{''.join(paras)}</p:txBody></p:sp>"
        f"</p:spTree></p:cSld></p:sld>"
    )


def _pptx(path: Path, slides: list[str]) -> Path:
    parts: dict[str, str] = {}
    for idx, slide in enumerate(slides, 1):
        parts[f"ppt/slides/slide{idx}.xml"] = slide
    return _write_zip(path, parts)


# ---------------------------------------------------------------------------
# 1. 4 adaptive postures
# ---------------------------------------------------------------------------
def test_canonical_postures_and_alias_normalization():
    ids = [p["id"] for p in postures.list_postures()]
    assert ids == ["flow_off", "fact_source_check", "dynamic_rubric", "executable_oracle"]
    assert postures.normalize_posture("standard") == "fact_source_check"
    assert postures.normalize_posture("strict") == "executable_oracle"
    assert postures.normalize_posture("paranoid") == "executable_oracle"
    assert postures.normalize_posture("dynamic") == "dynamic_rubric"
    assert postures.normalize_posture("flow") == "flow_off"
    assert postures.normalize_posture("not-a-posture", "") == ""


def test_auto_selection_from_task_and_files():
    assert postures.select_posture("implement the parser", ["src/parser.py"])["id"] == "executable_oracle"
    assert postures.select_posture("research the literature and cite sources", ["report.md"])["id"] == "fact_source_check"
    assert postures.select_posture("write an essay for the board", [])["id"] == "dynamic_rubric"
    assert postures.select_posture("", [])["id"] == "flow_off"
    assert postures.select_posture("", ["deck.pptx"])["id"] == "executable_oracle"
    info = postures.select_posture("", [])
    assert info["source"] == "auto"
    assert postures.should_skip_verification(info) is True


def test_override_manifest_and_project_config_precedence(tmp_path):
    # explicit override beats manifest
    chosen = postures.select_posture(
        "write an essay", [], override="flow_off", manifest={"verification_posture": "fact_source_check"},
    )
    assert chosen["id"] == "flow_off" and chosen["source"] == "override"
    # manifest beats project config/auto
    chosen = postures.select_posture(
        "write an essay", [], manifest={"verification_posture": "fact_source_check"}, project_root=str(tmp_path),
    )
    assert chosen["id"] == "fact_source_check" and chosen["source"] == "manifest"
    # project.yaml posture applies when manifest is silent; legacy "standard" means auto
    (tmp_path / ".swarm").mkdir()
    (tmp_path / ".swarm" / "project.yaml").write_text(
        "verification_posture: flow_off\nmax_polish_rounds: 0\n", encoding="utf-8"
    )
    chosen = postures.select_posture("implement something", ["a.py"], project_root=str(tmp_path))
    assert chosen["id"] == "flow_off" and chosen["source"] == "project_config"
    assert chosen["max_polish_rounds"] == 0
    (tmp_path / ".swarm" / "project.yaml").write_text("verification_posture: standard\n", encoding="utf-8")
    chosen = postures.select_posture("implement something", ["a.py"], project_root=str(tmp_path))
    assert chosen["id"] == "executable_oracle" and chosen["source"] == "auto"


def test_polish_rounds_default_two_and_zero_means_unlimited(tmp_path):
    plan = postures.select_posture("write a memo", [], override="dynamic_rubric")
    assert plan["max_polish_rounds"] == 2
    assert postures.polish_rounds_allowed(plan, 0) is True
    assert postures.polish_rounds_allowed(plan, 1) is True
    assert postures.polish_rounds_allowed(plan, 2) is False
    unlimited = postures.select_posture("write a memo", [], override="dynamic_rubric", max_polish_rounds=0)
    assert unlimited["max_polish_rounds"] == 0 and unlimited["unlimited_polish"] is True
    assert postures.polish_rounds_allowed(unlimited, 99) is True
    (tmp_path / ".swarm").mkdir()
    (tmp_path / ".swarm" / "project.yaml").write_text("max_polish_rounds: 0\n", encoding="utf-8")
    cfg = postures.select_posture("write a memo", [], override="dynamic_rubric", project_root=str(tmp_path))
    assert cfg["max_polish_rounds"] == 0


# ---------------------------------------------------------------------------
# 2. co-evolving rubrics
# ---------------------------------------------------------------------------
def test_rubric_generates_four_concrete_falsifier_backed_criteria():
    rubric = rubric_gen.generate_rubric("Build the quarterly workbook spreadsheet with totals", "dynamic_rubric")
    assert rubric["ok"] is True
    assert rubric["version"] == 1
    assert len(rubric["criteria"]) == 4
    keys = [c["key"] for c in rubric["criteria"]]
    assert "data_formulas" in keys
    for item in rubric["criteria"]:
        assert item["criterion"].strip()
        assert item["falsifier"].strip()
        assert item["status"] == "pending"
    again = rubric_gen.generate_rubric("Build the quarterly workbook spreadsheet with totals", "dynamic_rubric")
    assert again["id"] == rubric["id"]
    assert [c["id"] for c in again["criteria"]] == ["C1", "C2", "C3", "C4"]


def test_rubric_evolves_from_failures_without_duplicates():
    rubric = rubric_gen.generate_rubric("Write a research brief", "dynamic_rubric")
    evolved = rubric_gen.evolve_rubric(
        rubric,
        failures=[{"detail": "Citation [3] does not resolve to a reference entry"}],
        feedback="The conclusion repeats the intro.",
    )
    assert evolved["version"] == 2
    assert len(evolved["criteria"]) == 6
    added = evolved["criteria"][4:]
    assert all(c["source"].startswith("evolved:") for c in added)
    assert any("Citation [3]" in c["falsifier"] for c in added)
    again = rubric_gen.evolve_rubric(
        evolved, failures=["Citation [3] does not resolve to a reference entry"]
    )
    assert again["version"] == 2
    assert len(again["criteria"]) == 6


def test_rubric_write_markdown_and_polish_rounds(tmp_path):
    rubric = rubric_gen.generate_rubric("Draft the release note", "dynamic_rubric", max_polish_rounds=0)
    assert rubric_gen.polish_rounds_allowed(rubric, 50) is True
    written = rubric_gen.write_rubric(tmp_path, rubric)
    assert written["ok"] is True
    target = tmp_path / ".swarm" / "rubrics" / f"{rubric['slug']}.md"
    assert target.is_file()
    text = target.read_text(encoding="utf-8")
    assert "## Criteria" in text and "### C4:" in text and "falsifier:" in text
    assert "0 = unlimited" in text


# ---------------------------------------------------------------------------
# 3. anti-slop
# ---------------------------------------------------------------------------
def test_anti_slop_strips_filler_preserves_meaning_and_code_fences():
    source = (
        "It's important to note that we leverage cutting-edge tools.\n\n"
        "```python\n# It's important to note that this is a code comment\n```\n"
    )
    result = anti_slop.strip_slop(source)
    assert result["ok"] is True and result["changed"] is True
    assert "It's important to note that" not in result["cleaned"].split("```")[0]
    assert "leverage" not in result["cleaned"].split("```")[0]
    assert "cutting-edge" not in result["cleaned"].split("```")[0]
    assert result["cleaned"].startswith("We use modern tools.")
    # the fenced code block is untouched
    assert "# It's important to note that this is a code comment" in result["cleaned"]
    scan = anti_slop.scan(source)
    assert scan["ok"] is False
    assert all("code comment" not in f["match"] for f in scan["findings"])
    assert anti_slop.scan("The migration cuts latency by 14%.")["ok"] is True


def test_anti_slop_reads_project_custom_rules(tmp_path):
    (tmp_path / ".swarm" / "rubrics").mkdir(parents=True)
    (tmp_path / ".swarm" / "rubrics" / "anti-slop.md").write_text(
        "# Anti-slop\n- phrase: synergy\n- pattern: \\bvery\\s+unique\\b\n", encoding="utf-8"
    )
    scan = anti_slop.scan("This synergy is very unique.", project_root=str(tmp_path))
    assert scan["ok"] is False
    assert {f["rule"] for f in scan["findings"]} >= {"custom_1", "custom_2"}
    stripped = anti_slop.strip_slop("This synergy is very unique.", project_root=str(tmp_path))
    assert "synergy" not in stripped["cleaned"]
    assert "very unique" not in stripped["cleaned"]


# ---------------------------------------------------------------------------
# 4. fabrication forensics
# ---------------------------------------------------------------------------
def test_forensics_verifies_claims_and_badges_unsupported_ones():
    spans = [{
        "source": "tool:web_fetch",
        "text": 'Revenue grew 45% in 2024. Analysts said "Growth was broad-based across regions." See https://example.org/report',
    }]
    draft = (
        'Revenue grew 45% in 2024. Analysts said "Growth was broad-based across regions." '
        'See https://example.org/report and https://fake.example/x. Costs rose 17%.'
    )
    result = forensics.verify_claims(draft, spans)
    assert result["checked"] == 5
    assert result["supported"] == 3
    assert result["unsupported"] == 2
    assert result["ok"] is False
    by_claim = {c["claim"]: c for c in result["claims"]}
    assert by_claim["45%"]["status"] == "supported"
    assert by_claim["45%"]["confidence"] == 1.0
    assert "tool:web_fetch" in by_claim["45%"]["sources"]
    assert by_claim["17%"]["status"] == "unsupported"
    assert by_claim["17%"]["badge"] == "[Estimate]"
    assert by_claim["https://fake.example/x"]["badge"] == "[Assumption]"
    assert "17% [Estimate]" in result["annotated"]
    assert "https://fake.example/x [Assumption]" in result["annotated"]
    assert "https://example.org/report [Assumption]" not in result["annotated"]
    assert all("confidence" in card and "evidence" in card for card in result["cards"])
    md = forensics.render_cards_markdown(result["cards"])
    assert "## Confidence Cards" in md and "tool:web_fetch" in md


def test_forensics_never_duplicates_an_existing_badge_and_handles_no_spans():
    draft = "Costs rose 17% [Estimate]. See https://nope.example/y"
    result = forensics.verify_claims(draft, [])
    assert result["ok"] is False
    assert result["unsupported"] == 2
    assert result["annotated"].count("[Estimate]") == 1
    by_url = [c for c in result["claims"] if c["kind"] == "url"][0]
    assert by_url["badge"] == "[Assumption]"
    assert "https://nope.example/y [Assumption]" in result["annotated"]
    stat = [c for c in result["claims"] if c["kind"] == "stat"][0]
    assert stat["already_badged"] is True and stat["status"] == "assumed"
    cards = forensics.confidence_cards(draft, [])
    assert len(cards) == 2
    assert cards[0]["confidence"] <= 0.5


# ---------------------------------------------------------------------------
# 5. prose math
# ---------------------------------------------------------------------------
def test_prose_math_catches_108_percent_sum_and_passes_corrected():
    bad = "Housing is 60% of spend and operations is 48%, totaling 108% of the budget."
    result = prose_math.check_prose(bad)
    assert result["ok"] is False
    assert any(f["kind"] == "percentage_sum" and f["got"] == 108.0 for f in result["findings"])
    assert "108" in result["summary"]
    good = "Housing is 60% of spend and operations is 40%, totaling 100% of the budget."
    assert prose_math.check_prose(good)["ok"] is True


def test_prose_math_equations_word_operators_and_code_fences():
    wrong = prose_math.check_prose("The totals are 12 + 30 = 45.")
    assert wrong["ok"] is False
    assert wrong["findings"][0]["kind"] == "equation"
    assert wrong["findings"][0]["expected"] == 45.0
    assert wrong["findings"][0]["got"] == 42.0
    assert prose_math.check_prose("The totals are 12 + 30 = 42.")["ok"] is True
    assert prose_math.check_prose("Twelve items: 12 plus 30 equals 42.")["ok"] is True
    assert prose_math.check_prose("12 plus 30 equals 45.")["ok"] is False
    fenced = "```\n12 + 30 = 45\n60% + 48% = 108%\n```"
    assert prose_math.check_prose(fenced)["ok"] is True


def test_prose_math_percentage_total_mismatch_and_bullet_block():
    mismatch = "A is 30% of the budget and B is 30%, totaling 70% of the budget."
    res = prose_math.check_prose(mismatch)
    assert res["ok"] is False
    assert any(f["kind"] == "percentage_total_mismatch" for f in res["findings"])
    bullet = "Housing: 60%\nFood: 48%\nTotal: 108%\n"
    res2 = prose_math.check_prose(bullet)
    assert res2["ok"] is False
    assert any(f["kind"] == "percentage_sum" and f["got"] == 108.0 for f in res2["findings"])
    assert prose_math.check_prose("Housing: 60%\nFood: 40%\nTotal: 100%\n")["ok"] is True


# ---------------------------------------------------------------------------
# 6. pure-stdlib document auditor: xlsx
# ---------------------------------------------------------------------------
def test_xlsx_auditor_catches_static_totals_and_error_cells(tmp_path):
    bad = _xlsx(tmp_path / "bad.xlsx", [
        [
            _xc("A1", "Metric", t="inlineStr"), _xc("B1", "Q1", t="inlineStr"),
            _xc("C1", "Q2", t="inlineStr"), _xc("D1", "Total", t="inlineStr"),
        ],
        [
            _xc("A2", "Revenue", t="inlineStr"), _xc("B2", "10"),
            _xc("C2", "15"), _xc("D2", "25"),
        ],
        [
            _xc("A3", "Cost", t="inlineStr"), _xc("B3", "4"),
            _xc("C3", "6"), _xc("D3", "10"),
        ],
        [
            _xc("A4", "Broken", t="inlineStr"), _xc("E4", "#REF!", t="e"),
        ],
    ])
    result = doc_auditor.audit_file(bad)
    assert result["ok"] is False
    checks = {c["check"]: c for c in result["checks"]}
    assert checks["static_total"]["ok"] is False
    assert "D2" in checks["static_total"]["detail"]
    assert checks["cell_error"]["ok"] is False
    assert "#REF!" in checks["cell_error"]["detail"]
    assert any(f["type"] == "static_total" for f in result["findings"])
    assert result["meta"]["metric_totals"]["Revenue"] == 25.0


def test_xlsx_auditor_passes_live_formulas_and_catches_cached_mismatch(tmp_path):
    clean = _xlsx_clean(tmp_path / "clean.xlsx")
    result = doc_auditor.audit_file(clean, prose="Revenue totals 25.")
    assert result["ok"] is True, result["failures"]
    checks = {c["check"]: c for c in result["checks"]}
    assert checks["static_total"]["ok"] is True
    assert checks["cached_total"]["ok"] is True
    assert checks["prose_totals"]["ok"] is True

    stale = _xlsx(tmp_path / "stale.xlsx", [
        [
            _xc("A1", "Metric", t="inlineStr"), _xc("B1", "Q1", t="inlineStr"),
            _xc("C1", "Q2", t="inlineStr"), _xc("D1", "Total", t="inlineStr"),
        ],
        [
            _xc("A2", "Revenue", t="inlineStr"), _xc("B2", "10"),
            _xc("C2", "15"), _xc("D2", "99", f="SUM(B2:C2)"),
        ],
    ])
    stale_res = doc_auditor.audit_file(stale)
    assert stale_res["ok"] is False
    stale_checks = {c["check"]: c for c in stale_res["checks"]}
    assert stale_checks["static_total"]["ok"] is True
    assert stale_checks["cached_total"]["ok"] is False
    assert "SUM evaluates to 25" in stale_checks["cached_total"]["detail"]


def test_xlsx_auditor_reconciles_prose_summary_mismatch(tmp_path):
    clean = _xlsx_clean(tmp_path / "clean.xlsx")
    mismatch = doc_auditor.audit_file(clean, prose="Revenue totals 30.")
    assert mismatch["ok"] is False
    checks = {c["check"]: c for c in mismatch["checks"]}
    assert checks["prose_totals"]["ok"] is False
    assert "Revenue" in checks["prose_totals"]["detail"]
    expected = doc_auditor.audit_file(clean, spec={"expected_totals": {"Revenue": 25, "Cost": 10}})
    assert expected["ok"] is True, expected["failures"]


# ---------------------------------------------------------------------------
# 7. docx
# ---------------------------------------------------------------------------
def test_docx_auditor_passes_clean_and_catches_todo_and_missing_headings(tmp_path):
    clean_body = (
        _docx_p("Summary", "Heading1")
        + _docx_p("The rollout is on track.")
        + _docx_p("Method", "Heading1")
        + _docx_p("Measured weekly.")
        + _docx_table([["Metric", "Value"], ["Revenue", "25"]])
    )
    clean = _docx(tmp_path / "clean.docx", clean_body)
    result = doc_auditor.audit_file(clean, spec={"required_headings": ["Summary", "Method"]})
    assert result["ok"] is True, result["failures"]
    checks = {c["check"]: c for c in result["checks"]}
    assert checks["required_headings"]["ok"] is True
    assert checks["balanced_tables"]["ok"] is True
    assert checks["placeholders"]["ok"] is True

    bad_body = (
        _docx_p("Summary", "Heading1")
        + _docx_p("Analysis [TODO]: fill this in. Lorem ipsum dolor sit amet.")
        + _docx_table([["Metric", "Value"], ["Revenue"]])
        + _docx_p("Extra", "Heading1")
    )
    bad = _docx(tmp_path / "bad.docx", bad_body)
    bad_res = doc_auditor.audit_file(bad, spec={"required_headings": ["Summary", "Method"]})
    assert bad_res["ok"] is False
    bad_checks = {c["check"]: c for c in bad_res["checks"]}
    assert bad_checks["required_headings"]["ok"] is False
    assert "Method" in bad_checks["required_headings"]["detail"]
    assert bad_checks["placeholders"]["ok"] is False
    assert "[TODO]" in bad_checks["placeholders"]["detail"]
    assert bad_checks["balanced_tables"]["ok"] is False


def test_docx_auditor_validates_track_changes_when_redlining(tmp_path):
    valid = _docx(
        tmp_path / "tracked.docx",
        _docx_p("Summary", "Heading1")
        + '<w:p><w:ins w:id="1" w:author="Editor" w:date="2026-01-01T00:00:00Z"><w:r><w:t>New wording.</w:t></w:r></w:ins>'
        + '<w:del w:id="2" w:author="Editor" w:date="2026-01-01T00:00:00Z"><w:r><w:delText>Old wording.</w:delText></w:r></w:del></w:p>',
    )
    result = doc_auditor.audit_file(valid, spec={"required_headings": ["Summary"], "redline": True})
    assert result["ok"] is True, result["failures"]
    checks = {c["check"]: c for c in result["checks"]}
    assert checks["track_changes"]["ok"] is True
    assert result["meta"]["track_changes"] == 2

    # Missing author and <w:del> using <w:t> are invalid.
    invalid = _docx(
        tmp_path / "bad-tracked.docx",
        _docx_p("Summary", "Heading1")
        + '<w:p><w:ins w:id="1"><w:r><w:t>Added.</w:t></w:r></w:ins>'
        + '<w:del w:id="2" w:author="Editor"><w:r><w:t>Removed.</w:t></w:r></w:del></w:p>',
    )
    bad = doc_auditor.audit_file(invalid, spec={"required_headings": ["Summary"], "redline": True})
    assert bad["ok"] is False
    track = {c["check"]: c for c in bad["checks"]}["track_changes"]
    assert track["ok"] is False and "author" in track["detail"] and "delText" in track["detail"]
    # Redline requested with zero tracked changes fails.
    untracked = _docx(tmp_path / "plain.docx", _docx_p("Summary", "Heading1") + _docx_p("Body."))
    assert doc_auditor.audit_file(untracked, spec={"required_headings": ["Summary"], "redline": True})["ok"] is False


# ---------------------------------------------------------------------------
# 8. pptx / csv / html
# ---------------------------------------------------------------------------
def test_pptx_auditor_counts_outline_blank_slides_and_overflow(tmp_path):
    clean = _pptx(tmp_path / "clean.pptx", [
        _pptx_slide(["Quarterly Review", "Revenue and cost summary"]),
        _pptx_slide(["Highlights", "Revenue up 12%", "Costs flat"], bullets=True),
        _pptx_slide(["Next steps", "Ship the audit"]),
    ])
    result = doc_auditor.audit_file(clean, spec={"expected_slides": 3})
    assert result["ok"] is True, result["failures"]
    meta_slides = result["meta"]["slides"]
    assert [s["number"] for s in meta_slides] == [1, 2, 3]
    assert meta_slides[1]["bullets"] == 2

    mismatch = doc_auditor.audit_file(clean, spec={"expected_slides": 4})
    assert mismatch["ok"] is False
    assert {c["check"]: c for c in mismatch["checks"]}["slide_count"]["ok"] is False

    blank_and_tiny = _pptx(tmp_path / "blank.pptx", [
        _pptx_slide(["Click to add title"]),
        f'<p:sld xmlns:a="{PPTX_A}" xmlns:p="{PPTX_P}"><p:cSld><p:spTree/></p:cSld></p:sld>',
        _pptx_slide([" ".join(f"word{i}" for i in range(401))]),
    ])
    res = doc_auditor.audit_file(blank_and_tiny, spec={"outline": ["a", "b", "c"]})
    assert res["ok"] is False
    checks = {c["check"]: c for c in res["checks"]}
    assert checks["slide_count"]["ok"] is True
    assert checks["blank_slides"]["ok"] is False
    assert checks["slide_density"]["ok"] is False
    assert "401" in checks["slide_density"]["detail"]
    assert {s["number"] for s in res["meta"]["slides"] if s["blank"]} == {1, 2}


def test_csv_and_html_auditors(tmp_path):
    clean_csv = tmp_path / "clean.csv"
    clean_csv.write_text("Metric,Q1,Q2\nRevenue,10,15\nCost,4,6\n", encoding="utf-8")
    res = doc_auditor.audit_file(clean_csv)
    assert res["ok"] is True, res["failures"]
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("Metric,Q1,Q1\nRevenue,10\nCost,4,6,7\n, #REF!,\n", encoding="utf-8")
    bad = doc_auditor.audit_file(bad_csv, spec={"required_columns": ["Metric", "Q2"]})
    assert bad["ok"] is False
    checks = {c["check"]: c for c in bad["checks"]}
    assert checks["ragged_rows"]["ok"] is False
    assert checks["duplicate_header"]["ok"] is False
    assert checks["required_columns"]["ok"] is False
    assert checks["cell_error"]["ok"] is False

    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log(1);", encoding="utf-8")
    clean_html = tmp_path / "clean.html"
    clean_html.write_text(
        "<!doctype html><html><head><title>Report</title></head><body>"
        "<h1>Summary</h1><p>Done.</p><script src='assets/app.js'></script></body></html>",
        encoding="utf-8",
    )
    hres = doc_auditor.audit_file(clean_html, spec={"required_headings": ["Summary"]})
    assert hres["ok"] is True, hres["failures"]
    bad_html = tmp_path / "bad.html"
    bad_html.write_text(
        "<html><body><h1>Summary</h1><div>[TODO] fill me</div><img src='missing.png'></body></html>",
        encoding="utf-8",
    )
    bres = doc_auditor.audit_file(bad_html, spec={"required_headings": ["Summary", "Method"]})
    assert bres["ok"] is False
    hchecks = {c["check"]: c for c in bres["checks"]}
    assert hchecks["title"]["ok"] is False
    assert hchecks["required_headings"]["ok"] is False
    assert hchecks["placeholders"]["ok"] is False
    assert hchecks["relative_assets"]["ok"] is False


def test_doc_auditor_never_raises_on_corrupt_or_unsupported_inputs(tmp_path):
    corrupt = tmp_path / "broken.xlsx"
    corrupt.write_bytes(b"not a zip")
    res = doc_auditor.audit_file(corrupt)
    assert res["ok"] is False
    assert res["checks"][0]["check"] == "zip_open"
    assert doc_auditor.audit_file(tmp_path / "missing.docx")["ok"] is False
    unsupported = tmp_path / "file.xyz"
    unsupported.write_text("x", encoding="utf-8")
    ures = doc_auditor.audit_file(unsupported)
    assert ures["ok"] is False and ures["supported"] is False
    assert doc_auditor.kind_for_path("a.xlsx") == "xlsx" and doc_auditor.kind_for_path("a.txt") == ""
    # DOCTYPE/ENTITY payloads are rejected before XML parsing.
    evil = _write_zip(tmp_path / "evil.docx", {
        "word/document.xml": '<!DOCTYPE x [<!ENTITY a "b">]><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'
    })
    eres = doc_auditor.audit_file(evil)
    assert eres["ok"] is False
    assert "DOCTYPE/ENTITY" in eres["checks"][0]["detail"]


# ---------------------------------------------------------------------------
# 9. builtins wiring: new kinds, executable auditor, 4 postures
# ---------------------------------------------------------------------------
def test_builtins_build_plan_and_run_plan_wire_doc_auditor(tmp_path):
    bad = _xlsx(tmp_path / "book.xlsx", [
        [_xc("A1", "Metric", t="inlineStr"), _xc("B1", "Q1", t="inlineStr"), _xc("C1", "Total", t="inlineStr")],
        [_xc("A2", "Revenue", t="inlineStr"), _xc("B2", "10"), _xc("C2", "25")],
    ])
    plan = builtins.build_plan(["book.xlsx"], tmp_path)
    assert plan["oracle_type"] == "builtin"
    assert plan["kinds"] == ["xlsx"]
    assert plan["posture"] == "executable_oracle"
    result = builtins.run_plan(plan, root=tmp_path, manifest={})
    assert result["ok"] is False
    failed = {(c["file"], c["check"]) for c in result["failed_checks"]}
    assert ("book.xlsx", "static_total") in failed
    assert result["doc_audits"]["book.xlsx"]["ok"] is False
    assert result["posture"]["id"] == "executable_oracle"
    assert result["rubric"] and len(result["rubric"]["criteria"]) == 4

    clean = _xlsx_clean(tmp_path / "clean.xlsx")
    plan2 = builtins.build_plan(["clean.xlsx"], tmp_path, doc_spec={"prose": "Revenue totals 25."})
    result2 = builtins.run_plan(plan2, root=tmp_path, manifest={})
    assert result2["ok"] is True, result2["failures"]
    assert result2["doc_audits"]["clean.xlsx"]["ok"] is True


def test_builtins_flow_off_skips_and_dynamic_rubric_runs_prose_math_and_anti_slop(tmp_path):
    bad_py = tmp_path / "bad.py"
    bad_py.write_text("def broken(:\n", encoding="utf-8")
    plan = builtins.build_plan(["bad.py"], tmp_path, posture="flow_off")
    flowed = builtins.run_plan(plan, root=tmp_path, manifest={})
    assert flowed["ok"] is True and flowed["skipped"] is True and flowed["checks"] == []
    assert flowed["posture"]["id"] == "flow_off"

    doc = tmp_path / "draft.md"
    doc.write_text(
        "# Draft\n\nIt's important to note that the plan works. Housing is 60% of spend and "
        "operations is 48%, totaling 108% of the budget.\n",
        encoding="utf-8",
    )
    plan2 = builtins.build_plan(["draft.md"], tmp_path, posture="dynamic_rubric")
    res = builtins.run_plan(plan2, root=tmp_path, manifest={})
    assert res["ok"] is False
    failed = {c["check"] for c in res["failed_checks"]}
    assert "prose_math" in failed
    assert "anti_slop" in failed
    assert res["posture"]["id"] == "dynamic_rubric"
    assert res["posture"]["max_polish_rounds"] == 2
    assert res["rubric"] and len(res["rubric"]["criteria"]) == 4

    clean_doc = tmp_path / "clean.md"
    clean_doc.write_text("# Draft\n\nThe plan ships on Monday. 12 + 30 = 42.\n", encoding="utf-8")
    res_clean = builtins.run_plan(builtins.build_plan(["clean.md"], tmp_path, posture="dynamic_rubric"), root=tmp_path, manifest={})
    assert res_clean["ok"] is True, res_clean["failures"]


def test_builtins_fact_source_check_runs_forensics_against_spans(tmp_path):
    doc = tmp_path / "brief.md"
    doc.write_text(
        '# Brief\n\nThe API grew 45% in 2024. See https://example.org/report.\n', encoding="utf-8"
    )
    plan = builtins.build_plan(["brief.md"], tmp_path, posture="fact_source_check")
    supported = builtins.run_plan(
        plan, root=tmp_path, manifest={},
        spans=[{"source": "tool:fetch", "text": "API grew 45% in 2024. https://example.org/report"}],
    )
    assert supported["ok"] is True, supported["failures"]
    assert supported["posture"]["id"] == "fact_source_check"
    assert supported["forensics"] and supported["forensics"][0]["unsupported"] == 0

    unsupported = builtins.run_plan(
        plan, root=tmp_path, manifest={},
        spans=[{"source": "tool:fetch", "text": "API grew 12% in 2024. https://other.example/x"}],
    )
    assert unsupported["ok"] is False
    failed = {c["check"] for c in unsupported["failed_checks"]}
    assert "forensics" in failed
    assert unsupported["forensics"][0]["unsupported"] == 2


def test_builtins_reads_posture_from_manifest(tmp_path):
    doc = tmp_path / "memo.md"
    doc.write_text("# Memo\n\nWe shipped the release.\n", encoding="utf-8")
    plan = builtins.build_plan(["memo.md"], tmp_path)
    res = builtins.run_plan(plan, root=tmp_path, manifest={"verification_posture": "executable_oracle"})
    assert res["posture"]["id"] == "executable_oracle"
    assert res["posture"]["source"] == "manifest"
    assert res["ok"] is True


# ---------------------------------------------------------------------------
# 10. voice distiller
# ---------------------------------------------------------------------------
VOICE_SAMPLES = [
    "We shipped the audit on Monday. It was quick; the team was happy. Don't overthink the rollout.",
    "The numbers don't lie. Revenue grew 12% this quarter, and costs stayed flat. I'd keep the plan simple.",
    "Write the short version first. Then tighten every sentence until it earns its place. That's the whole method.",
    "Our readers want specifics, not filler. Give them one clear point per paragraph. Show the evidence.",
]


def test_voice_distiller_enforces_three_to_ten_samples():
    two = voice.distill_samples(VOICE_SAMPLES[:2])
    assert two["ok"] is False and two["code"] == "too_few_samples"
    eleven = voice.distill_samples(VOICE_SAMPLES * 3)
    assert eleven["ok"] is False and eleven["code"] == "too_many_samples"
    profile = voice.distill_samples(VOICE_SAMPLES)
    assert profile["ok"] is True
    assert profile["sample_count"] == 4
    assert profile["total_words"] > 30
    assert profile["avg_sentence_words"] > 0
    assert profile["sentence_words_range"]["max"] >= profile["sentence_words_range"]["min"]
    assert profile["rules"] and all(r["rule"] and r["why"] for r in profile["rules"])
    assert "conversational" in profile["tone"]
    assert voice.distill_samples(VOICE_SAMPLES) == profile


def test_voice_distiller_writes_voice_md_and_reads_files(tmp_path):
    written = voice.write_voice_rubric(tmp_path, samples=VOICE_SAMPLES)
    assert written["ok"] is True
    target = Path(written["path"])
    assert target.is_file()
    assert target.name == "voice.md" and target.parent.name == "rubrics"
    assert not (tmp_path / ".swarm").exists()
    text = target.read_text(encoding="utf-8")
    assert "# Voice Profile" in text and "## Rules" in text and "## Metrics" in text
    assert "avg_sentence_words" in text
    assert len(voice.voice_rules(tmp_path)) >= 4
    assert voice.load_voice_rubric(tmp_path)["ok"] is True

    paths = []
    for idx, sample in enumerate(VOICE_SAMPLES, 1):
        p = tmp_path / f"sample{idx}.txt"
        p.write_text(sample, encoding="utf-8")
        paths.append(str(p))
    files_profile = voice.distill_files(paths + [str(tmp_path / "missing.txt")])
    assert files_profile["ok"] is True
    assert files_profile["sample_count"] == 4
    assert any(e["error"] == "not found" for e in files_profile.get("file_errors") or [])
    too_few = voice.distill_files(paths[:2] + [str(tmp_path / "missing.txt")])
    assert too_few["ok"] is False and too_few["code"] == "too_few_samples"
