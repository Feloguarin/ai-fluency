#!/usr/bin/env python3
"""Build the V2 report into the engine.

1. Stitch report/template.html with its includes (styles.css, extra.css and report.js) into
   one self-contained HTML template.
2. Put that template inside insight.py, between the REPORT_TEMPLATE_V2 markers, so the
   single-file engine (also run as `curl ... | python3 -`) carries its own report.
3. Copy insight.py to docs/app/engine/insight.py (the browser runs that copy).
4. Write docs/example/index.html: the report filled with tests/fixtures/report_v2_sample.json.

`python3 tools/build_engine.py --check` changes nothing and exits 1 if any output is stale.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = os.path.join(ROOT, "report")
ENGINE = os.path.join(ROOT, "insight.py")
ENGINE_COPY = os.path.join(ROOT, "docs", "app", "engine", "insight.py")
SAMPLE = os.path.join(ROOT, "tests", "fixtures", "report_v2_sample.json")
EXAMPLE = os.path.join(ROOT, "docs", "example", "index.html")

BEGIN = "# >>> REPORT_TEMPLATE_V2"
END = "# <<< REPORT_TEMPLATE_V2"
INCLUDE = re.compile(r"/\*@include ([\w.-]+)\*/")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def template():
    html = INCLUDE.sub(lambda m: read(os.path.join(REPORT, m.group(1))).strip(), read(os.path.join(REPORT, "template.html")))
    if '"""' in html or html.endswith("\\"):
        raise SystemExit('report template must not contain """ or end with a backslash')
    return html


def fill(html, data):
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return html.replace("/*AIF_DATA*/null", blob, 1)


def engine_with(html):
    src = read(ENGINE)
    a, b = src.find(BEGIN), src.find(END)
    if a < 0 or b < 0:
        return None
    line_end = src.index("\n", a) + 1
    block = 'REPORT_TEMPLATE_V2 = r"""' + html + '"""\n'
    return src[:line_end] + block + src[b:]


def main(argv):
    check = "--check" in argv
    html = template()
    outputs = {}
    new_engine = engine_with(html)
    if new_engine is None:
        print("note: insight.py has no REPORT_TEMPLATE_V2 markers yet; skipping the engine step")
        new_engine = read(ENGINE)
    else:
        outputs[ENGINE] = new_engine
    outputs[ENGINE_COPY] = new_engine
    with open(SAMPLE, encoding="utf-8") as f:
        sample = json.load(f)
    outputs[EXAMPLE] = fill(html, dict(sample, example=True))
    stale = []
    for path, text in outputs.items():
        old = read(path) if os.path.exists(path) else None
        if old != text:
            stale.append(os.path.relpath(path, ROOT))
            if not check:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
    if check:
        if stale:
            print("stale (run python3 tools/build_engine.py): " + ", ".join(stale))
            return 1
        print("build is up to date")
        return 0
    print("wrote: " + (", ".join(stale) if stale else "nothing (already up to date)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
