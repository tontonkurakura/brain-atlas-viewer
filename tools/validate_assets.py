#!/usr/bin/env python3
"""brain-atlas-viewer の静的アセット・JSON・GLB・HTML 内スクリプトを検証する。"""

from __future__ import annotations

import json
import pathlib
import re
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent


def check_json_files(errors: list[str]) -> None:
    json_files = sorted(ROOT.rglob("*.json"))
    if not json_files:
        errors.append("JSON ファイルが見つかりません")
        return
    for path in json_files:
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"JSON 構文エラー: {path.relative_to(ROOT)}: {exc}")
    print(f"[OK] JSON 検証: {len(json_files)} 件")


def check_glb_files(errors: list[str]) -> None:
    glb_files = sorted(ROOT.glob("*.glb"))
    if not glb_files:
        errors.append("GLB ファイルが見つかりません")
        return
    for path in glb_files:
        data = path.read_bytes()
        if len(data) < 12:
            errors.append(f"GLB ヘッダ不足: {path.name}")
            continue
        magic, version, length = struct.unpack("<4sII", data[:12])
        if magic != b"glTF":
            errors.append(f"GLB マジック不正: {path.name} ({magic!r})")
        if version != 2:
            errors.append(f"GLB バージョン不正: {path.name} (v{version})")
        if length != len(data):
            errors.append(f"GLB 長さ不一致: {path.name} (header={length}, actual={len(data)})")
    print(f"[OK] GLB 検証: {len(glb_files)} 件")


def check_slice_assets(errors: list[str]) -> None:
    meta_path = ROOT / "assets" / "slice_metadata.json"
    if not meta_path.exists():
        errors.append("assets/slice_metadata.json が存在しません")
        return
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    planes = list(meta.get("planes", {}).keys())
    expected_files = [
        "t1_atlas.webp",
        "label_atlas.webp",
        "label_atlas_macro.webp",
        "label_atlas_glasser.webp",
        "label_atlas_network.webp",
        "label_atlas_arterial.webp",
        "label_atlas_aal3.webp",
    ]
    checked = 0
    for plane in planes:
        for fname in expected_files:
            p = ROOT / "assets" / plane / fname
            if not p.exists() or p.stat().st_size == 0:
                errors.append(f"スライス画像欠損: {p.relative_to(ROOT)}")
            checked += 1
    print(f"[OK] スライス画像検証: {checked} 件 ({', '.join(planes)})")


def check_viewer_html(errors: list[str]) -> None:
    viewer_path = ROOT / "viewer.html"
    html = viewer_path.read_text(encoding="utf-8")

    # 1. importmap と参照アセットの存在確認
    importmap_match = re.search(
        r'<script\s+type="importmap"\s*>(.*?)</script>', html, flags=re.DOTALL
    )
    importmap: dict[str, str] = {}
    if importmap_match:
        try:
            parsed = json.loads(importmap_match.group(1))
            importmap = parsed.get("imports", {})
        except Exception as exc:
            errors.append(f"viewer.html importmap JSON エラー: {exc}")

    for key, target in importmap.items():
        if target.startswith("./"):
            p = ROOT / target[2:]
            if not p.exists():
                errors.append(f"importmap 参照先が存在しません: {key} -> {target}")

    for asset in sorted(set(re.findall(r"""["']([^"'\s]+\.(?:glb|json))["']""", html))):
        if asset.startswith(("http://", "https://")):
            continue
        p = ROOT / asset.lstrip("./")
        if not p.exists():
            errors.append(f"viewer.html 参照アセットが存在しません: {asset}")

    # 2. インライン JS の構文チェック (node --check)
    scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.DOTALL)
    js_checked = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, (attrs, body) in enumerate(scripts):
            if 'type="importmap"' in attrs or not body.strip():
                continue
            ext = ".mjs" if 'type="module"' in attrs else ".js"
            tmp_file = pathlib.Path(tmpdir) / f"script_{idx}{ext}"
            tmp_file.write_text(body, encoding="utf-8")
            proc = subprocess.run(
                ["node", "--check", str(tmp_file)],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                errors.append(
                    f"viewer.html script#{idx} JS 構文エラー:\n{proc.stderr.strip()}"
                )
            js_checked += 1
    print(f"[OK] viewer.html 検証: importmap={len(importmap)} 件, inline scripts={js_checked} 件")


def main() -> int:
    errors: list[str] = []
    check_json_files(errors)
    check_glb_files(errors)
    check_slice_assets(errors)
    check_viewer_html(errors)

    if errors:
        print("\n検証エラー:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("\nすべての検証に合格しました。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
