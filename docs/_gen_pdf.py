# Generates docs/system-architecture.pdf from the markdown doc.
# Renders markdown with marked.js and Mermaid diagrams, then prints via Chrome.
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MD = ROOT / "docs" / "system-architecture.md"
HTML = ROOT / "docs" / "_architecture_render.html"
PDF = ROOT / "docs" / "system-architecture.pdf"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

md_text = MD.read_text(encoding="utf-8")

html = f"""<!doctype html>
<html><head><meta charset="utf-8">
<title>BizzMan — System Architecture</title>
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; max-width: 960px;
         margin: 40px auto; padding: 0 24px; color: #1a1a1a; line-height: 1.55; }}
  h1 {{ border-bottom: 3px solid #2563eb; padding-bottom: 8px; }}
  h2 {{ border-bottom: 1px solid #ddd; padding-bottom: 4px; margin-top: 40px; }}
  code {{ background: #f1f5f9; padding: 2px 6px; border-radius: 4px; font-size: 0.9em; }}
  pre {{ background: #0f172a; color: #e2e8f0; padding: 16px; border-radius: 8px;
        overflow-x: auto; }}
  pre code {{ background: none; padding: 0; color: inherit; }}
  table {{ border-collapse: collapse; width: 100%; margin: 16px 0; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 8px 12px; text-align: left; }}
  th {{ background: #f1f5f9; }}
  .mermaid {{ background: #fff; text-align: center; margin: 20px 0; }}
  .mermaid svg {{ max-width: 100%; height: auto; }}
</style>
</head><body>
<div id="app"></div>
<script src="https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"></script>
<script>
const md = {json.dumps(md_text)};
document.getElementById('app').innerHTML = marked.parse(md);
mermaid.initialize({{ startOnLoad: false, theme: 'neutral', securityLevel: 'loose' }});
(async () => {{
  const blocks = document.querySelectorAll('pre code.language-mermaid');
  for (const code of blocks) {{
    const pre = code.parentElement;
    const div = document.createElement('div');
    div.className = 'mermaid';
    div.textContent = code.textContent;
    pre.replaceWith(div);
  }}
  await mermaid.run({{ nodes: document.querySelectorAll('.mermaid') }});
  document.title = 'DONE';
}})();
</script>
</body></html>"""

HTML.write_text(html, encoding="utf-8")

subprocess.run([
    CHROME,
    "--headless=new",
    "--disable-gpu",
    "--no-pdf-header-footer",
    "--virtual-time-budget=30000",
    f"--print-to-pdf={PDF}",
    HTML.as_uri(),
], check=True)

print(f"PDF written: {PDF}")
