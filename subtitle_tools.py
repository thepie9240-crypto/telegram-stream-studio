"""Sinhala preparation adapted from the user-supplied subtitle bot.
Only text conversion and job-private font copies; never patches system fonts.
"""
import codecs
import os
from pathlib import Path
import re
import shutil
import subprocess

def installed_families():
    families = {'noto sans sinhala'} if os.environ.get('STUDIO_FONT_DIR') else set()
    if shutil.which('fc-list'):
        result = subprocess.run(['fc-list', ':', 'family'], capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            families.update(f.strip().lower() for line in result.stdout.splitlines() for f in line.split(',') if f.strip())
    return families

SI_MARKS = set("ංඃ්‍‌") | {chr(c) for c in range(0x0dcf, 0x0de0)} | {"ෲ", "ෳ"}
ZWJ = "‍"
HAS_SINHALA = re.compile("[඀-෿]")


def merge_sinhala_marks(text):
    toks = re.split(r"(\{[^}]*\})", text)   # ඔත්තේ index = {override tags}
    last = -1
    for i, t in enumerate(toks):
        if i % 2 == 1 or not t:
            continue
        if last >= 0:
            prev, cur = toks[last], t
            while cur and (cur[0] in SI_MARKS or prev[-1] == ZWJ):
                prev += cur[0]
                cur = cur[1:]
            toks[last], toks[i] = prev, cur
        if toks[i]:
            last = i
    return "".join(toks)


def read_text_file(path):
    raw = Path(path).read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Save subtitles as UTF-8 or UTF-16; unsupported text encoding.")


def prep_ass(src, dst):
    text = read_text_file(src)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")

    # ---- Pass 1: Events format + සිංහල අඩංගු Styles හොයනවා, Karaoke Marks ඈඳනවා ----
    sec, ev_cols, text_idx = "", [], 9
    si_styles, merged = set(), 0
    for n, line in enumerate(lines):
        low = line.strip().lower()
        if low.startswith("["):
            sec = low
        elif sec.startswith("[events") and low.startswith("format:"):
            ev_cols = [c.strip().lower() for c in line.split(":", 1)[1].split(",")]
            text_idx = len(ev_cols) - 1
        elif sec.startswith("[events") and low.startswith("dialogue:"):
            head, body = line.split(":", 1)
            parts = body.lstrip().split(",", text_idx)
            if len(parts) <= text_idx:
                continue
            if HAS_SINHALA.search(parts[text_idx]):
                st_idx = ev_cols.index("style") if "style" in ev_cols else 3
                si_styles.add(parts[st_idx].strip().lstrip("*").lower())
                si_styles.update(name.strip().lstrip('*').lower()
                                 for name in re.findall(r'\\r([^\\}]+)', parts[text_idx]))
                new = merge_sinhala_marks(parts[text_idx])
                if new != parts[text_idx]:
                    merged += 1
                    parts[text_idx] = new
                    lines[n] = head + ": " + ",".join(parts)

    # ---- Pass 2: නැති Fonts ආදේශ කරනවා ----
    fams = installed_families()
    si_font = "Noto Sans Sinhala" if "noto sans sinhala" in fams else "Noto Sans"
    latin_font = "Noto Sans" if "noto sans" in fams else si_font
    replaced, spacing_fixed = set(), set()

    def fix(name, sinhala):
        clean = name.strip().lstrip("@")
        if not clean or clean.lower() in fams:
            return name
        replaced.add(clean)
        return si_font if sinhala else latin_font

    sec, font_idx, name_idx, sp_idx = "", 1, 0, -1
    for n, line in enumerate(lines):
        low = line.strip().lower()
        if low.startswith("["):
            sec = low
        elif sec.startswith("[v4") and low.startswith("format:"):
            cols = [c.strip().lower() for c in line.split(":", 1)[1].split(",")]
            font_idx = cols.index("fontname") if "fontname" in cols else 1
            name_idx = cols.index("name") if "name" in cols else 0
            sp_idx = cols.index("spacing") if "spacing" in cols else -1
        elif sec.startswith("[v4") and low.startswith("style:"):
            head, body = line.split(":", 1)
            parts = body.lstrip().split(",")
            if len(parts) > font_idx:
                is_si = parts[name_idx].strip().lstrip("*").lower() in si_styles
                parts[font_idx] = 'Noto Sans Sinhala' if is_si else fix(parts[font_idx], False)
                # Letter-spacing ≠ 0 නම් libass සිංහල Shaping කැඩෙනවා (ෙ ො ේ වැරදි තැනට යනවා)
                if is_si and 0 <= sp_idx < len(parts):
                    try:
                        if float(parts[sp_idx]) != 0:
                            spacing_fixed.add(parts[name_idx].strip())
                    except ValueError:
                        pass
                    parts[sp_idx] = "0"
                lines[n] = head + ": " + ",".join(parts)
        elif sec.startswith("[events") and low.startswith(("dialogue:", "comment:")):
            sinhala = bool(HAS_SINHALA.search(line))
            if "\\fn" in line:
                line = re.sub(r"\\fn([^\\}]+)", lambda m: "\\fn" + ('Noto Sans Sinhala' if sinhala else fix(m.group(1), False)), line)
            if sinhala and "\\fsp" in line:
                line = re.sub(r"\\fsp[-+]?[\d.]*", r"\\fsp0", line)
            lines[n] = line

    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return sorted(replaced), merged



def srt_to_ass(src, dst, w, h):
    text = read_text_file(src).replace("\r\n", "\n").replace("\r", "\n")
    tc = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")

    def ts(hh, mm, ss, ms):
        cs = int(round(int(ms.ljust(3, "0")[:3]) / 10))
        total = int(hh) * 3600 + int(mm) * 60 + int(ss) + cs // 100
        return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}.{cs % 100:02d}"

    def color(m):
        c = m.group(1).lstrip("#")
        return "{\\c&H%s%s%s&}" % (c[4:6], c[2:4], c[0:2])

    def conv(t):
        an = re.search(r"\{\\an[1-9]\}", t)
        pos = an.group(0) if an else ""
        t = re.sub(r"\{[^}]*\}", "", t)
        t = t.replace("{", "(").replace("}", ")")
        t = re.sub(r"<(/?)(i|b|u|s)>", lambda m: "{\\%s%d}" % (m.group(2).lower(), 0 if m.group(1) else 1),
                   t, flags=re.I)
        t = re.sub(r"<font[^>]*color=[\"']?(#?[0-9a-fA-F]{6})[\"']?[^>]*>", color, t, flags=re.I)
        t = re.sub(r"</font>", r"{\\c}", t, flags=re.I)
        t = re.sub(r"<[^>]+>", "", t)
        return pos + t.strip().replace("\n", "\\N")

    events = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.split("\n")
        for i, l in enumerate(lines):
            m = tc.search(l)
            if m:
                body = conv("\n".join(lines[i + 1:]))
                if body:
                    g = m.groups()
                    events.append(f"Dialogue: 0,{ts(*g[:4])},{ts(*g[4:])},Default,,0,0,0,,{body}")
                break

    fams = installed_families()
    font = "Noto Sans Sinhala" if "noto sans sinhala" in fams else "Noto Sans"
    size = max(18, round(h * 0.058))
    ass = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\n"
           "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
           "Alignment, MarginL, MarginR, MarginV, Encoding\n"
           f"Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,"
           f"{max(1.5, h / 360):.1f},{max(0.5, h / 720):.1f},2,{round(w * 0.04)},{round(w * 0.04)},{round(h * 0.05)},1\n\n"
           "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
           + "\n".join(events) + "\n")
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write(ass)
    return len(events)


def prepare_subtitle(source, folder, width=1280, height=720):
    """Return one libass filter, applied inside the video encoding graph."""
    from fontTools.ttLib import TTFont
    source, folder = Path(source), Path(folder)
    fonts = folder / 'fonts'
    fonts.mkdir(exist_ok=True)
    for index, family in enumerate(('Noto Sans Sinhala:style=Regular', 'Noto Sans Sinhala:style=Bold')):
        bundled = os.environ.get('STUDIO_FONT_DIR')
        if bundled:
            path = str(Path(bundled) / ('NotoSansSinhala-Bold.ttf' if index else 'NotoSansSinhala-Regular.ttf'))
        else:
            path = subprocess.run(['fc-match', '-f', '%{file}', family], capture_output=True,
                                  text=True, check=True, timeout=15).stdout.strip()
        font = TTFont(path)
        try:
            if 0x0D9A not in (font.getBestCmap() or {}):
                raise ValueError('Noto Sans Sinhala font is missing. Install fonts-noto-core.')
            # Match the supplied bot workaround, scoped to disposable font copies.
            for table in font['cmap'].tables:
                table.cmap.pop(0x25CC, None)
            for name in font['name'].names:
                if name.nameID in (1, 4, 6, 16):
                    label = 'StudioSinhala' if name.nameID == 6 else 'Studio Sinhala'
                    if index and name.nameID in (4, 6):
                        label += '-Bold'
                    name.string = label.encode(name.getEncoding(), errors='replace')
            font.save(fonts / f'sinhala-{index}.ttf')
        finally:
            font.close()
    converted = folder / 'converted.ass'
    if source.suffix.lower() == '.srt':
        if not srt_to_ass(source, converted, width, height):
            raise ValueError('Subtitle contains no valid SRT cues.')
    elif source.suffix.lower() == '.ass':
        converted.write_text(read_text_file(source), encoding='utf-8')
    else:
        raise ValueError('Upload a .srt or .ass subtitle.')
    prepared = folder / 'sub.ass'
    replaced, merged = prep_ass(converted, prepared)
    text = prepared.read_text(encoding='utf-8')
    if not re.search(r'^Dialogue:', text, re.M | re.I):
        raise ValueError('Subtitle contains no ASS dialogue.')
    prepared.write_text(text.replace('Noto Sans Sinhala', 'Studio Sinhala'), encoding='utf-8')
    print(f'Subtitles ready: complex Sinhala shaping, spacing=0, {merged} cluster fixes.')
    # Paths are generated by tempfile, with no user-provided filename fragments.
    return f"ass=filename='{prepared.as_posix()}':fontsdir='{fonts.as_posix()}':shaping=complex"

