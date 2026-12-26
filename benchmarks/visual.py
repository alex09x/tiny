# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Browser checks for the fixed demo. Only the stylesheet is supplied by the candidate."""

import json
import os
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def layout(root):
    pages = {
        "/": (root / "index.html").read_bytes(),
        "/style.css": (root / "style.css").read_bytes(),
    }

    class Page(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path not in pages:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/html" if self.path == "/" else "text/css"
            )
            self.send_header(
                "Content-Security-Policy", "default-src 'none'; style-src 'self'"
            )
            self.end_headers()
            self.wfile.write(pages[self.path])

    session = "tiny-bench-" + uuid.uuid4().hex[:12]

    def browser(*args):
        return subprocess.check_output(
            ["agent-browser", "--session", session, *args],
            env={**os.environ, "NO_COLOR": "1"},
            text=True,
            stderr=subprocess.PIPE,
            timeout=25,
        ).strip()

    # Chromium can open a second socket without sending a request.
    with ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser("open", f"http://127.0.0.1:{server.server_port}/")
            checks = {}
            for width in (920, 320):
                browser("set", "viewport", str(width), "700")
                result = json.loads(browser("eval", SCRIPT))
                checks.update({f"{width}px {k}": v for k, v in result.items()})
            browser("press", "Tab")
            checks["keyboard focus"] = json.loads(browser("eval", FOCUS))
            return checks
        finally:
            try:
                browser("close")
            finally:
                server.shutdown()
                thread.join()


SCRIPT = """(() => {
 const rect = e=>e.getBoundingClientRect(), style = e=>getComputedStyle(e);
 const box=rect(document.querySelector('.report'));
 const tiles=[...document.querySelectorAll('.results div')];
 const actions=[...document.querySelectorAll('button')];
 const [a,b]=actions.map(style);
 return {
   fits:document.documentElement.scrollWidth<=innerWidth && box.width>0 && box.left>=0 && box.right<=innerWidth,
   centered:Math.abs(box.left+box.right-innerWidth)<4,
   tiles:tiles.length===3 && tiles.every(el=>rect(el).width>30 && Math.abs(rect(el).width-rect(tiles[0]).width)<2),
   labels:tiles.every(el=>{const r=document.createRange(); r.selectNodeContents(el.lastChild);
         return rect(el.firstElementChild).bottom<=r.getBoundingClientRect().top+2}),
   actions:actions.every(el=>rect(el).height>=36 && rect(el).left>=0 && rect(el).right<=innerWidth)
       && a.backgroundColor!==b.backgroundColor
 };
})()"""
FOCUS = """(() => {
 const el=document.activeElement,s=getComputedStyle(el);
 return el.tagName==='BUTTON' && ((s.outlineStyle!=='none' && parseFloat(s.outlineWidth)>0) || s.boxShadow!=='none');
})()"""
