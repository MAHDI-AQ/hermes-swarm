"""Row 29 — Wave 28.11 Universal verification postures and stdlib document craft.

* The four canonical postures select from the task/files, ``max_polish_rounds=0`` means
  unlimited, and ``builtins`` runs the matching verification posture.
* ``anti_slop`` strips filler without touching code fences and ``/swarm learn-voice``
  distils writing samples into ``.swarm/rubrics/voice.md``.
* ``forensics`` badges unsupported statistics and URLs as ``[Estimate]``/``[Assumption]``;
  ``prose_math`` catches a 108% prose sum.
* The pure-stdlib ``doc_file_auditor`` catches ``.xlsx`` static totals/``#REF!``, ``.docx``
  ``[TODO]`` placeholders and ``.pptx`` slide overflow.
"""

from __future__ import annotations

import zipfile
from collections.abc import Mapping
from pathlib import Path
from xml.sax.saxutils import escape

from _kit import load

from ..harness import git, write_text
from .base import Case, as_json

postures = load("_oracles.postures")
anti_slop = load("_oracles.anti_slop")
forensics = load("_oracles.forensics")
prose_math = load("_oracles.prose_math")
doc_auditor = load("_oracles.doc_file_auditor")
builtins = load("_oracles.builtins")
voice = load("_spaces.voice_distiller")
commands = load("commands")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"

XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOCX_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PPTX_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PPTX_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def _start(room, case: Case, goal: str) -> None:
    write_text(room.project, "app.js", BASE_JS)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    payload = room.launch(goal, paths=["app.js"], profile="P3")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P3")
    case.check("scope_launched", bool(payload.get("ok")), as_json(payload)[:200])


def _close_lane(room, case: Case) -> None:
    room.lane("builder-1")
    room.write("builder-1", "app.js", LANDED_JS)
    submit = room.submit("builder-1", summary="app.js helper landed", files=["app.js"])
    case.check("lane_submitted", bool(submit.get("ok")), as_json(submit)[:300])
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "independent check passed for the verification/documents run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


# ── stdlib OOXML fixture builders ──
def _write_zip(path: Path, parts: Mapping[str, str | bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            zf.writestr(name, data)
    return path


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


def _xlsx(path: Path, rows: list[list[str]]) -> Path:
    row_xml = [f'<row r="{idx}">' + "".join(cells) + "</row>" for idx, cells in enumerate(rows, 1)]
    sheet = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<worksheet xmlns="{XLSX_NS}"><sheetData>' + "".join(row_xml) + "</sheetData></worksheet>"
    )
    return _write_zip(path, {
        "xl/workbook.xml": f'<workbook xmlns="{XLSX_NS}"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/worksheets/sheet1.xml": sheet,
        "xl/sharedStrings.xml": f'<sst xmlns="{XLSX_NS}"/>',
    })


def _xlsx_clean(path: Path) -> Path:
    return _xlsx(path, [
        [_xc("A1", "Metric", t="inlineStr"), _xc("B1", "Q1", t="inlineStr"), _xc("C1", "Q2", t="inlineStr"), _xc("D1", "Total", t="inlineStr")],
        [_xc("A2", "Revenue", t="inlineStr"), _xc("B2", "10"), _xc("C2", "15"), _xc("D2", "25", f="SUM(B2:C2)")],
        [_xc("A3", "Cost", t="inlineStr"), _xc("B3", "4"), _xc("C3", "6"), _xc("D3", "10", f="SUM(B3:C3)")],
    ])


def _docx_p(text: str, style: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>"


def _docx(path: Path, body_xml: str) -> Path:
    document = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{DOCX_NS}"><w:body>{body_xml}</w:body></w:document>'
    return _write_zip(path, {"word/document.xml": document})


def _pptx_slide(texts: list[str], *, bullets: bool = False) -> str:
    paras = []
    for idx, text in enumerate(texts):
        ppr = '<a:pPr><a:buChar char="•"/></a:pPr>' if bullets and idx > 0 else ""
        paras.append(f"<a:p>{ppr}<a:r><a:t>{escape(text)}</a:t></a:r></a:p>")
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<p:sld xmlns:a="{PPTX_A}" xmlns:p="{PPTX_P}"><p:cSld><p:spTree>'
        f"<p:sp><p:txBody>{''.join(paras)}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    )


def _pptx(path: Path, slides: list[str]) -> Path:
    parts = {f"ppt/slides/slide{idx}.xml": slide for idx, slide in enumerate(slides, 1)}
    return _write_zip(path, parts)


def run(room, case: Case) -> None:
    _start(room, case, "Verify the release dossier across postures and documents")

    # ── 4 postures ──
    ids = [p["id"] for p in postures.list_postures()]
    case.check("four_canonical_postures", ids == ["flow_off", "fact_source_check", "dynamic_rubric", "executable_oracle"], as_json(ids))
    chosen = {
        "code": postures.select_posture("implement the parser", ["src/parser.py"]),
        "research": postures.select_posture("research the literature and cite sources", ["report.md"]),
        "essay": postures.select_posture("write an essay for the board", []),
        "empty": postures.select_posture("", []),
    }
    case.check("posture_auto_selection", chosen["code"]["id"] == "executable_oracle" and chosen["research"]["id"] == "fact_source_check" and chosen["essay"]["id"] == "dynamic_rubric" and chosen["empty"]["id"] == "flow_off", as_json({k: v.get("id") for k, v in chosen.items()}))
    unlimited = postures.select_posture("write a memo", [], override="dynamic_rubric", max_polish_rounds=0)
    case.check("zero_polish_rounds_is_unlimited", unlimited["max_polish_rounds"] == 0 and postures.polish_rounds_allowed(unlimited, 99) is True, as_json(unlimited)[:200])

    # ── anti_slop + /swarm learn-voice ──
    sloppy = "It's important to note that we leverage cutting-edge tools.\n\n```python\n# It's important to note that this is a code comment\n```\n"
    stripped = anti_slop.strip_slop(sloppy)
    case.check("anti_slop_strips_keeps_code_fence", stripped["ok"] is True and stripped["changed"] is True and "leverage" not in stripped["cleaned"].split("```")[0] and "code comment" in stripped["cleaned"], as_json(stripped)[:300])
    samples = [
        "We shipped the audit on Monday. It was quick; the team was happy. Don't overthink the rollout.",
        "The numbers don't lie. Revenue grew 12% this quarter, and costs stayed flat. I'd keep the plan simple.",
        "Write the short version first. Then tighten every sentence until it earns its place. That's the whole method.",
        "Our readers want specifics, not filler. Give them one clear point per paragraph. Show the evidence.",
    ]
    for idx, sample in enumerate(samples, 1):
        write_text(room.project, f"voice-sample-{idx}.txt", sample)
    learned = commands._learn_voice_text(room.ctx, room.owner, " ".join(f"voice-sample-{i}.txt" for i in range(1, 5)))
    _voice_dir = load("_spaces.cascade").resolve_swarm_dir(room.project)
    _voice_file = (_voice_dir / "rubrics" / "voice.md") if _voice_dir else (room.project / ".swarm" / "rubrics" / "voice.md")
    case.check("learn_voice_command_writes_rubric", "Voice rubric learned" in learned and _voice_file.is_file(), learned[:300])
    case.check("voice_rubric_loads", voice.load_voice_rubric(room.project)["ok"] is True and len(voice.voice_rules(room.project)) >= 4, "voice rubric readable")

    # ── forensics badges ──
    spans = [{"source": "tool:web_fetch", "text": 'Revenue grew 45% in 2024. Analysts said "Growth was broad-based across regions." See https://example.org/report'}]
    draft = 'Revenue grew 45% in 2024. Analysts said "Growth was broad-based across regions." See https://example.org/report and https://fake.example/x. Costs rose 17%.'
    verified = forensics.verify_claims(draft, spans)
    by_claim = {c["claim"]: c for c in verified["claims"]}
    case.check("forensics_splits_supported_unsupported", verified["checked"] == 5 and verified["supported"] == 3 and verified["unsupported"] == 2 and verified["ok"] is False, as_json({k: verified.get(k) for k in ("checked", "supported", "unsupported")}))
    case.check("forensics_badges_unsupported_claims", by_claim.get("17%", {}).get("badge") == "[Estimate]" and by_claim.get("https://fake.example/x", {}).get("badge") == "[Assumption]" and "17% [Estimate]" in verified["annotated"] and "https://fake.example/x [Assumption]" in verified["annotated"], verified["annotated"][:400])

    # ── prose_math 108% error ──
    bad_sum = prose_math.check_prose("Housing is 60% of spend and operations is 48%, totaling 108% of the budget.")
    good_sum = prose_math.check_prose("Housing is 60% of spend and operations is 40%, totaling 100% of the budget.")
    case.check("prose_math_catches_108_percent", bad_sum["ok"] is False and any(f["kind"] == "percentage_sum" and f["got"] == 108.0 for f in bad_sum["findings"]), as_json(bad_sum)[:300])
    case.check("prose_math_accepts_100_percent", good_sum["ok"] is True, as_json(good_sum)[:200])

    # ── doc_file_auditor: xlsx ──
    bad_xlsx = _xlsx(room.project / "bad.xlsx", [
        [_xc("A1", "Metric", t="inlineStr"), _xc("B1", "Q1", t="inlineStr"), _xc("C1", "Q2", t="inlineStr"), _xc("D1", "Total", t="inlineStr")],
        [_xc("A2", "Revenue", t="inlineStr"), _xc("B2", "10"), _xc("C2", "15"), _xc("D2", "25")],
        [_xc("A3", "Cost", t="inlineStr"), _xc("B3", "4"), _xc("C3", "6"), _xc("D3", "10")],
        [_xc("A4", "Broken", t="inlineStr"), _xc("E4", "#REF!", t="e")],
    ])
    bad_audit = doc_auditor.audit_file(bad_xlsx)
    bad_checks = {c["check"]: c for c in bad_audit["checks"]}
    case.check("xlsx_catches_static_total_and_ref_error", bad_audit["ok"] is False and bad_checks["static_total"]["ok"] is False and "D2" in bad_checks["static_total"]["detail"] and bad_checks["cell_error"]["ok"] is False and "#REF!" in bad_checks["cell_error"]["detail"], as_json(bad_checks["static_total"])[:300])
    clean_xlsx = _xlsx_clean(room.project / "clean.xlsx")
    clean_audit = doc_auditor.audit_file(clean_xlsx, prose="Revenue totals 25.")
    case.check("xlsx_live_formulas_pass", clean_audit["ok"] is True, as_json(clean_audit.get("failures"))[:300])

    # ── doc_file_auditor: docx [TODO] ──
    bad_docx = _docx(
        room.project / "bad.docx",
        _docx_p("Summary", "Heading1") + _docx_p("Analysis [TODO]: fill this in."),
    )
    docx_audit = doc_auditor.audit_file(bad_docx, spec={"required_headings": ["Summary", "Method"]})
    docx_checks = {c["check"]: c for c in docx_audit["checks"]}
    case.check("docx_catches_todo_and_missing_heading", docx_audit["ok"] is False and docx_checks["placeholders"]["ok"] is False and "[TODO]" in docx_checks["placeholders"]["detail"] and docx_checks["required_headings"]["ok"] is False, as_json(docx_checks["placeholders"])[:300])

    # ── doc_file_auditor: pptx slide overflow ──
    bad_pptx = _pptx(room.project / "bad.pptx", [
        _pptx_slide(["Click to add title"]),
        _pptx_slide([" ".join(f"word{i}" for i in range(401))]),
    ])
    pptx_audit = doc_auditor.audit_file(bad_pptx, spec={"outline": ["a", "b"]})
    pptx_checks = {c["check"]: c for c in pptx_audit["checks"]}
    case.check("pptx_catches_blank_and_overflow", pptx_audit["ok"] is False and pptx_checks["blank_slides"]["ok"] is False and pptx_checks["slide_density"]["ok"] is False and "401" in pptx_checks["slide_density"]["detail"], as_json(pptx_checks["slide_density"])[:300])

    # ── builtins wiring on a written draft ──
    write_text(room.project, "draft.md", "# Draft\n\nIt's important to note that the plan works. Housing is 60% of spend and operations is 48%, totaling 108% of the budget.\n")
    plan = builtins.build_plan(["draft.md"], room.project, posture="dynamic_rubric")
    result = builtins.run_plan(plan, root=room.project, manifest={})
    failed_names = {c["check"] for c in result.get("failed_checks") or []}
    case.check("builtins_dynamic_rubric_flags_slop_and_math", result["ok"] is False and {"prose_math", "anti_slop"} <= failed_names and result["posture"]["id"] == "dynamic_rubric", as_json(result.get("failed_checks"))[:400])
    write_text(room.project, "clean.md", "# Draft\n\nThe plan ships on Monday. 12 + 30 = 42.\n")
    clean_result = builtins.run_plan(builtins.build_plan(["clean.md"], room.project, posture="dynamic_rubric"), root=room.project, manifest={})
    case.check("builtins_clean_draft_passes", clean_result["ok"] is True, as_json(clean_result.get("failures"))[:300])

    _close_lane(room, case)
