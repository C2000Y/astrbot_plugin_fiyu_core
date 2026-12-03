"""Build a self-contained browser preview from real production assets.

Run from an extracted package: python tests/build_webui_preview.py OUTPUT.html
No AstrBot host, server, framework, browser install or credentials required.
The generated preview is separate from the plugin and uses only synthetic data.
"""
import argparse
import json
from pathlib import Path
import sys

PLUGIN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PLUGIN.parent))
from astrbot_plugin_fiyu_core import __version__
from astrbot_plugin_fiyu_core.core.config import SCHEMA, defaults, PLATFORM_CHOICES
from astrbot_plugin_fiyu_core.core.presets import REUSABLE, LABELS
from astrbot_plugin_fiyu_core.core.session_config import OVERRIDE_FIELDS, PRESETS


def build():
    view=PLUGIN/"views"/"dashboard"
    html=(view/"index.html").read_text(encoding="utf-8")
    css=(view/"style.css").read_text(encoding="utf-8")
    js=(view/"app.js").read_text(encoding="utf-8")
    bridge=(PLUGIN/"tests"/"preview_bridge.js").read_text(encoding="utf-8")
    data=json.dumps(dict(schema=SCHEMA,config=defaults(),platform_choices=PLATFORM_CHOICES,version=__version__,
                         modules={k:sorted(v) for k,v in REUSABLE.items()},session_modules={k:sorted(v) for k,v in OVERRIDE_FIELDS.items()},
                         templates=[dict(id=k,name=LABELS.get(k,k),kind="template",values=v) for k,v in PRESETS.items()]),ensure_ascii=False).replace("<","\\u003c")
    html=html.replace('<link rel="stylesheet" href="./style.css" />',f"<style>\n{css}\n</style>")
    html=html.replace('<script type="module" src="./app.js"></script>',"")
    # Include no remote scripts/assets, even in a browser with internet access.
    csp='<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; connect-src \'none\'; font-src \'none\'; base-uri \'none\'; form-action \'none\'">'
    html=html.replace("<head>","<head>\n"+csp)
    return html.replace("</body>", f"<script>\nwindow.__FIYU_PREVIEW_FIXTURE__={data};\n{bridge}\n</script>\n<script type=\"module\">\n{js}\n</script>\n</body>")


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("output",type=Path);args=parser.parse_args()
    if args.output.suffix.lower()!=".html":parser.error("Output must be an HTML file")
    args.output.write_text(build(),encoding="utf-8")
    print(args.output.resolve())
