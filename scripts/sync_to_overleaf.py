#!/usr/bin/env python3
"""Optional utility: push a local .tex file into an existing Overleaf CE project in-place."""

import http.cookiejar
import json
import os
import re
import sys
import urllib.parse
import urllib.request


def sync_tex_to_overleaf(tex_path: str, compile_after: bool = True):
    base = os.environ.get("OVERLEAF_URL", "http://127.0.0.1:8880").rstrip("/")
    email = os.environ.get("OVERLEAF_EMAIL", "")
    password = os.environ.get("OVERLEAF_PASSWORD", "")
    project_id = os.environ.get("OVERLEAF_PROJECT_ID", "")
    folder_id = os.environ.get("OVERLEAF_ROOT_FOLDER_ID", "")
    target_name = os.environ.get("OVERLEAF_MAIN_TEX", "main.tex")

    if not all([email, password, project_id, folder_id]):
        raise RuntimeError(
            "Missing Overleaf env vars: set OVERLEAF_EMAIL, OVERLEAF_PASSWORD, "
            "OVERLEAF_PROJECT_ID, and OVERLEAF_ROOT_FOLDER_ID in .env"
        )

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(cj),
    )

    def get_csrf(path: str) -> str:
        html = opener.open(base + path).read().decode("utf-8", "ignore")
        m = re.search(r'name="ol-csrfToken"\s+content="([^"]+)"', html) or re.search(
            r'name="_csrf"[^>]*value="([^"]+)"', html
        )
        return m.group(1) if m else ""

    csrf = get_csrf("/login")
    data = urllib.parse.urlencode({"_csrf": csrf, "email": email, "password": password}).encode()
    opener.open(
        urllib.request.Request(
            base + "/login",
            data=data,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "X-Csrf-Token": csrf,
            },
        )
    )

    csrf = get_csrf(f"/project/{project_id}")
    tex_bytes = open(tex_path, "rb").read()
    boundary = "----OverleafACPSyncBoundary9911"
    body = b"".join(
        [
            f'--{boundary}\r\nContent-Disposition: form-data; name="relativePath"\r\n\r\nnull\r\n'.encode(),
            f'--{boundary}\r\nContent-Disposition: form-data; name="name"\r\n\r\n{target_name}\r\n'.encode(),
            f'--{boundary}\r\nContent-Disposition: form-data; name="type"\r\n\r\ntext/x-tex\r\n'.encode(),
            f'--{boundary}\r\nContent-Disposition: form-data; name="qqfile"; filename="{target_name}"\r\nContent-Type: text/x-tex\r\n\r\n'.encode()
            + tex_bytes
            + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    req = urllib.request.Request(
        f"{base}/project/{project_id}/upload?folder_id={folder_id}",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
            "X-Csrf-Token": csrf,
        },
    )
    res = json.loads(opener.open(req).read().decode("utf-8"))
    print("SYNC_UPLOAD:", res)

    if compile_after:
        comp_req = urllib.request.Request(
            f"{base}/project/{project_id}/compile?enable_pdf_caching=true",
            data=json.dumps(
                {"rootDoc_id": None, "draft": False, "check": "silent", "incrementalCompilesEnabled": True}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json", "X-Csrf-Token": csrf},
        )
        comp = json.loads(opener.open(comp_req).read().decode("utf-8"))
        print("SYNC_COMPILE:", comp.get("status"))
    return res


if __name__ == "__main__":
    tex = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("TEX_FILE", "./examples/sample_resume.tex")
    sync_tex_to_overleaf(tex)
