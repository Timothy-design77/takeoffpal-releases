"""Generate the deterministic 3-sheet mixed-trade PDF fixture (A1.1, E1.1, M1.1) used by
installed E2E test agents on Windows, macOS, and Linux so non-E sheets are never skipped.

  python3 e2e/make_mixed_fixture.py <output.pdf>
"""
import hashlib
import sys
from pathlib import Path

PAGES = [
    (
        'A1.1 ARCHITECTURAL FLOOR PLAN',
        '0.5 w 36 36 1152 720 re S 120 140 960 500 re S '
        'BT /F1 22 Tf 60 720 Td (A1.1 ARCHITECTURAL FLOOR PLAN - OFFICE SUITE) Tj '
        '0 -32 Td /F1 14 Tf (ROOM 101 CONFERENCE - 2 DUPLEX RECEPTACLES, 4 LED TROFFERS) Tj ET',
    ),
    (
        'E1.1 ELECTRICAL POWER PLAN',
        '0.5 w 36 36 1152 720 re S 200 200 m 900 200 l 900 600 l 200 600 l h S '
        '260 260 24 24 re S 460 260 24 24 re S 660 260 24 24 re S '
        'BT /F1 22 Tf 60 720 Td (E1.1 ELECTRICAL POWER PLAN) Tj '
        '0 -32 Td /F1 14 Tf (PANEL LP-1: 3 DUPLEX RECEPTACLES, 2 GFI OUTLETS, 1 EXIT SIGN) Tj ET',
    ),
    (
        'M1.1 MECHANICAL PLAN',
        '0.5 w 36 36 1152 720 re S 180 180 840 440 re S 300 320 160 80 re S '
        'BT /F1 22 Tf 60 720 Td (M1.1 MECHANICAL PLAN) Tj '
        '0 -32 Td /F1 14 Tf (RTU-1 DISCONNECT 60A 3P AND EXHAUST FAN EF-1 CIRCUIT) Tj ET',
    ),
]


def build_pdf() -> bytes:
    # Objects: 1=Catalog, 2=Pages, 3=Font, then pairs (Page, Content) per sheet.
    page_ids = [4 + i * 2 for i in range(len(PAGES))]
    objects = [
        '<< /Type /Catalog /Pages 2 0 R >>',
        f'<< /Type /Pages /Kids [{" ".join(f"{pid} 0 R" for pid in page_ids)}] /Count {len(PAGES)} >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ]
    for i, (_title, stream) in enumerate(PAGES):
        content_id = 5 + i * 2
        objects.append(
            f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1224 792] '
            f'/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>'
        )
        objects.append(f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream')

    body, offsets = '%PDF-1.4\n', []
    for index, item in enumerate(objects):
        offsets.append(len(body))
        body += f'{index + 1} 0 obj\n{item}\nendobj\n'
    xref = len(body)
    body += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'
    body += ''.join(f'{o:010d} 00000 n \n' for o in offsets)
    body += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'
    return body.encode('latin-1')


def write_mixed_pdf(path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_pdf())
    return path


def main() -> int:
    if len(sys.argv) != 2:
        print('Usage: python3 e2e/make_mixed_fixture.py <output.pdf>', file=sys.stderr)
        return 2
    out = write_mixed_pdf(Path(sys.argv[1]))
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f'{digest}  {out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
