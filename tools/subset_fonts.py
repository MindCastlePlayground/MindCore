"""Rebuild the console's offline fonts using local copies of Google Fonts."""

from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'build' / 'font-sources'
OUTPUT = ROOT / 'assets' / 'fonts'


def write_font(name, filename, codepoints):
    options = subset.Options()
    options.layout_features.append('tnum')
    options.name_IDs.extend([13, 14])
    with TTFont(SOURCE / f'{name}.ttf', recalcTimestamp=False) as font:
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(unicodes=codepoints)
        subsetter.subset(font)
        font.flavor = 'woff2'
        font.save(OUTPUT / filename)
    license_file = f'{name}-OFL.txt'
    lines = (SOURCE / license_file).read_text(encoding='utf-8').splitlines()
    (OUTPUT / license_file).write_text(''.join(line.rstrip() + '\n' for line in lines),
                                       encoding='utf-8', newline='\n')


if __name__ == '__main__':
    OUTPUT.mkdir(parents=True, exist_ok=True)
    text = ''.join((ROOT / path).read_text(encoding='utf-8')
                   for path in ('console.html', 'console.js', 'console_app.py'))
    latin = set(range(32, 127)) | set(range(160, 256)) | set(range(0x2000, 0x2070))
    write_font('Manrope', 'manrope-latin.woff2', latin)
    write_font('NotoSansSC', 'noto-sans-sc.woff2', {ord(c) for c in text if not c.isascii()})
