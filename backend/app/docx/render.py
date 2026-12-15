"""Render a .docx to PDF with Microsoft Word (COM, via PowerShell), for measurement.

This is the comparison side, not the engine: Word lays out the .docx the way a
user will see it, and the existing comparison engine then measures that PDF
against the original. Requires Word on Windows.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
try {
    $doc = $word.Documents.Open($env:WB_DOCX_IN, $false, $true, $false)
    try {
        #EDIT#
        $doc.Repaginate()
        # first page of every section (wdActiveEndPageNumber = 3), so pages can be paired with the PDF's
        $starts = @(foreach ($s in $doc.Sections) { [int]$s.Range.Characters.First.Information(3) })
        Set-Content -Path $env:WB_SECTIONS_OUT -Value (ConvertTo-Json -InputObject $starts -Compress) -Encoding ascii
        $doc.ExportAsFixedFormat($env:WB_PDF_OUT, 17)
    } finally { $doc.Close(0) }
} finally {
    $word.Quit()
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($word)
}
"""


class WordUnavailable(RuntimeError):
    pass


def word_available() -> bool:
    if os.name != "nt" or not shutil.which("powershell"):
        return False
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        if any(Path(root, "Microsoft Office").glob("**/WINWORD.EXE")):
            return True
    return False


def docx_to_pdf(docx: Path, pdf: Path, timeout: float = 180, edit: str = "") -> list[int]:
    """Render with Word. Returns the 1-based Word page on which each section starts.

    edit: optional PowerShell statements run on the opened document ($doc, read-only,
    never saved) before it is exported - tests use it to edit like a user would."""
    if os.name != "nt":
        raise WordUnavailable("Word rendering needs Windows with Microsoft Word installed.")
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.unlink(missing_ok=True)
    sections = pdf.with_suffix(".sections.json")
    sections.unlink(missing_ok=True)
    env = dict(os.environ, WB_DOCX_IN=str(docx.resolve()), WB_PDF_OUT=str(pdf.resolve()), WB_SECTIONS_OUT=str(sections.resolve()))
    encoded = base64.b64encode(_SCRIPT.replace("#EDIT#", edit).encode("utf-16-le")).decode()
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise WordUnavailable("PowerShell not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Word did not finish within {timeout:.0f} s (a dialog may be open in a hidden Word instance).") from exc
    if proc.returncode != 0 or not pdf.exists():
        msg = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError("Word could not render the document: " + (" ".join(msg[:4]) if msg else f"exit code {proc.returncode}"))
    starts = json.loads(sections.read_text(encoding="ascii"))
    sections.unlink(missing_ok=True)
    return [int(x) for x in (starts if isinstance(starts, list) else [starts])]
