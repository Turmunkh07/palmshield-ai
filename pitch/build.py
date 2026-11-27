"""Render pitch/deck.html to PDF, per-slide PNGs, and an image-based PPTX."""
import os
from playwright.sync_api import sync_playwright
from pptx import Presentation
from pptx.util import Emu

D = os.path.dirname(os.path.abspath(__file__))
html = "file://" + os.path.join(D, "deck.html")
shots = []
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    pg = b.new_page(viewport={"width": 1920, "height": 1080})
    pg.goto(html)
    pg.wait_for_timeout(500)
    pg.pdf(path=os.path.join(D, "PalmShield_AI_pitch.pdf"), width="1920px", height="1080px", print_background=True)
    n = pg.eval_on_selector_all("section.s", "e => e.length")
    for i in range(n):
        el = pg.query_selector_all("section.s")[i]
        path = os.path.join(D, f"slide{i + 1}.png")
        el.screenshot(path=path)
        shots.append(path)
    b.close()

prs = Presentation()
prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
for s in shots:
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    sl.shapes.add_picture(s, 0, 0, prs.slide_width, prs.slide_height)
prs.save(os.path.join(D, "PalmShield_AI_pitch.pptx"))
print(len(shots), "slides")
