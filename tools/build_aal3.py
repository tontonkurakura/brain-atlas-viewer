#!/usr/bin/env python3
"""AAL3（166 区分）をビューアのアトラスとして作る。

    python tools/build_aal3.py

読むもの（ref/aal3/）
  AAL3v1_1mm.nii.gz / .nii.txt   ラベル画像と番号表（Rolls et al., NeuroImage 2020）
  aal3_ja.json                    旧ブログ版アトラスの日本語解説（166 区分）

書くもの
  assets/{sagittal,coronal,axial}/label_atlas_aal3.webp   断面のラベル画像
  assets/slice_metadata.json の atlas.labels.aal3          上の画像の場所
  brain_aal3.glb                                            区分ごとの 3D モデル（量子化済み）
  labels.json の AAL3-* 項目 / notes.json の aal3 節        一覧と解説

**AAL3 は MNI 空間（Colin27 系）で配られている。**このビューアの断面は MNI152 の
256³ 格子なので、最近傍で格子を合わせるだけにしてある（位置合わせはしない）。
DKT の海馬・被殻・尾状核・視床・扁桃体と比べると重心で 2〜3 mm ずれる。

依存は numpy と Pillow だけ。3D モデルは区分ごとに Surface Nets で面を張り、
Taubin 平滑化をかける。大きい区分（1,500 ボクセル超）は 2 mm に間引いてから
張る（1 mm のままだと 68 万頂点・量子化後でも 16MB になる）。
"""
import gzip
import hashlib
import json
import os
import struct
import sys
from colorsys import hsv_to_rgb

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import quantize_glb  # noqa: E402

REF = os.path.join(ROOT, 'ref', 'aal3')
ATLAS = 'aal3'
PREFIX = 'AAL3-'
GROUPS = ['前頭葉', '頭頂葉', '側頭葉', '後頭葉', '島皮質', '大脳辺縁系',
          '大脳基底核', '間脳', '脳幹', '小脳']
BIG = 1500      # これより大きい区分は 2 mm に間引いてから面を張る
TILE, GRID = 256, 16


# ───────── 読み込み ─────────
def read_nifti(path):
    b = gzip.open(path).read()
    assert struct.unpack('<i', b[:4])[0] == 348, 'NIfTI-1 (little endian) ではない'
    dim = struct.unpack('<8h', b[40:56])
    dtype = struct.unpack('<h', b[70:72])[0]
    off = int(struct.unpack('<f', b[108:112])[0])
    srow = np.array(struct.unpack('<12f', b[280:328]), float).reshape(3, 4)
    assert dtype == 2, f'uint8 以外のラベル画像（datatype {dtype}）'
    nx, ny, nz = dim[1:4]
    vol = np.frombuffer(b[off:off + nx * ny * nz], np.uint8).reshape(nz, ny, nx).transpose(2, 1, 0)
    aff = np.eye(4); aff[:3] = srow
    return vol, aff


def split(name):
    if name.endswith('_L'): return name[:-2], 'L'
    if name.endswith('_R'): return name[:-2], 'R'
    return name, None


# ───────── 色（大分類ごとに色相を決め、区分ごとに少しずつずらす） ─────────
HUE = {'前頭葉': 0.62, '頭頂葉': 0.15, '側頭葉': 0.33, '後頭葉': 0.80, '島皮質': 0.47,
       '大脳辺縁系': 0.95, '大脳基底核': 0.06, '間脳': 0.53, '脳幹': 0.10, '小脳': 0.72}


def colors(bases_by_group):
    out, used = {}, set()
    for g, bases in bases_by_group.items():
        n = len(bases)
        for i, b in enumerate(bases):
            t = i / max(n - 1, 1)
            h = (HUE[g] + (t - .5) * .12) % 1
            s = .45 + .45 * ((i * 7) % 5) / 4
            v = .55 + .4 * ((i * 3) % 4) / 3
            c = tuple(int(round(x * 255)) for x in hsv_to_rgb(h, s, v))
            while c in used:                       # 重なったら明るさをずらす
                c = (c[0], c[1], (c[2] + 7) % 256)
            used.add(c); out[b] = list(c)
    return out


# ───────── 3D：Surface Nets + Taubin ─────────
def surface_nets(mask):
    """ボクセル中心を格子点とみなし、境界をまたぐセルに 1 頂点を置いて四角形でつなぐ。
    頂点は「値が変わる辺の中点」の平均。面は外向き（符号付き体積が正）。"""
    m = np.pad(mask, 1).astype(np.int8)
    X, Y, Z = m.shape
    corners = [(a, b, d) for a in (0, 1) for b in (0, 1) for d in (0, 1)]
    c = [m[a:X - 1 + a, b:Y - 1 + b, d:Z - 1 + d] for a, b, d in corners]
    s = sum(c)
    active = (s > 0) & (s < 8)
    idx = -np.ones(active.shape, np.int64)
    n = int(active.sum()); idx[active] = np.arange(n)
    acc = np.zeros((n, 3)); cnt = np.zeros(n)
    cv = [ci[active] for ci in c]
    for p in range(8):
        for q in range(p + 1, 8):
            if sum(abs(np.subtract(corners[p], corners[q]))) != 1: continue
            diff = cv[p] != cv[q]
            acc[diff] += (np.array(corners[p]) + np.array(corners[q])) / 2.0
            cnt[diff] += 1
    verts = np.argwhere(active) + acc / cnt[:, None]
    faces = []
    for ax in range(3):
        sl0 = [slice(None)] * 3; sl1 = [slice(None)] * 3
        sl0[ax] = slice(0, -1); sl1[ax] = slice(1, None)
        d = m[tuple(sl1)] - m[tuple(sl0)]
        pts = np.argwhere(d != 0); sgn = d[d != 0]
        o = [i for i in range(3) if i != ax]
        ok = ((pts[:, o[0]] >= 1) & (pts[:, o[1]] >= 1)
              & (pts[:, o[0]] <= m.shape[o[0]] - 2) & (pts[:, o[1]] <= m.shape[o[1]] - 2))
        pts, sgn = pts[ok], sgn[ok]

        def cell(du, dv):
            q = pts.copy(); q[:, o[0]] -= du; q[:, o[1]] -= dv
            return idx[q[:, 0], q[:, 1], q[:, 2]]
        quad = np.stack([cell(1, 1), cell(0, 1), cell(0, 0), cell(1, 0)], 1)
        flip = sgn > 0
        quad[flip] = quad[flip][:, ::-1]
        if ax == 1: quad = quad[:, ::-1]
        faces.append(np.concatenate([quad[:, [0, 1, 2]], quad[:, [0, 2, 3]]]))
    faces = np.concatenate(faces)
    # どの面にも使われない頂点は捨てる（平滑化で原点へ流れていく）
    used = np.zeros(n, bool); used[faces.ravel()] = True
    remap = np.cumsum(used) - 1
    return verts[used] - 1, remap[faces]


def taubin(v, f, it=15, lam=.5, mu=-.53):
    e = np.unique(np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), 1), axis=0)
    deg = np.maximum(np.bincount(e.ravel(), minlength=len(v)), 1).astype(float)[:, None]
    for _ in range(it):
        for k in (lam, mu):
            s = np.zeros_like(v)
            np.add.at(s, e[:, 0], v[e[:, 1]]); np.add.at(s, e[:, 1], v[e[:, 0]])
            v = v + k * (s / deg - v)
    return v


def vertex_normals(v, f):
    fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    n = np.zeros_like(v)
    for k in range(3): np.add.at(n, f[:, k], fn)
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    return n / np.where(ln == 0, 1, ln)


def region_mesh(mask, aff):
    """1 区分のメッシュを世界座標（mm）で返す。"""
    nz = np.nonzero(mask)
    lo = np.array([max(a.min() - 2, 0) for a in nz])
    hi = np.array([a.max() + 3 for a in nz])
    sub = mask[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
    if sub.sum() > BIG:
        sh = [(s + 1) // 2 * 2 for s in sub.shape]
        p = np.zeros(sh, np.float32); p[:sub.shape[0], :sub.shape[1], :sub.shape[2]] = sub
        d = p.reshape(sh[0] // 2, 2, sh[1] // 2, 2, sh[2] // 2, 2).mean((1, 3, 5)) >= .5
        v, f = surface_nets(d)
        v = v * 2 + .5
    else:
        v, f = surface_nets(sub)
    v = v + lo
    v = (np.c_[v, np.ones(len(v))] @ aff.T)[:, :3]
    v = taubin(v, f)
    return v.astype(np.float32), vertex_normals(v, f).astype(np.float32), f.astype(np.uint32)


def write_glb(path, items):
    """items: [(name, color, verts, normals, faces)]"""
    j = {'asset': {'version': '2.0', 'generator': 'brain-atlas-viewer/tools/build_aal3.py'},
         'scene': 0, 'scenes': [{'nodes': list(range(len(items)))}],
         'nodes': [], 'meshes': [], 'materials': [], 'accessors': [], 'bufferViews': [],
         'buffers': [{'byteLength': 0}]}
    blob = bytearray()

    def view(arr, target):
        while len(blob) % 4: blob.append(0)
        j['bufferViews'].append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': arr.nbytes, 'target': target})
        blob.extend(arr.tobytes())
        return len(j['bufferViews']) - 1

    for i, (name, col, v, n, f) in enumerate(items):
        ai = len(j['accessors'])
        j['accessors'] += [
            {'bufferView': view(f.ravel(), 34963), 'componentType': 5125, 'count': int(f.size),
             'type': 'SCALAR', 'max': [int(f.max())], 'min': [int(f.min())]},
            {'bufferView': view(v, 34962), 'componentType': 5126, 'count': len(v), 'type': 'VEC3',
             'max': v.max(0).tolist(), 'min': v.min(0).tolist()},
            {'bufferView': view(n, 34962), 'componentType': 5126, 'count': len(n), 'type': 'VEC3'}]
        j['materials'].append({'name': name, 'doubleSided': False, 'pbrMetallicRoughness': {
            'baseColorFactor': [c / 255 for c in col] + [1.0], 'metallicFactor': 0.0, 'roughnessFactor': .8}})
        j['meshes'].append({'name': name, 'primitives': [{'attributes': {'POSITION': ai + 1, 'NORMAL': ai + 2},
                                                           'indices': ai, 'mode': 4, 'material': i}]})
        j['nodes'].append({'name': name, 'mesh': i})
    j['buffers'][0]['byteLength'] = len(blob)
    quantize_glb.write_glb(path, j, bytes(blob))


# ───────── 断面 ─────────
def resample(vol, aff, meta):
    """ビューアの 256³ 格子（MNI152）へ最近傍で写す。"""
    A = np.array(meta['affine'])
    n = meta['shape'][0]
    i = np.arange(n)
    w = [A[k, k] * i + A[k, 3] for k in range(3)]
    inv = np.linalg.inv(aff)
    assert np.allclose(inv[:3, :3], np.diag(np.diag(inv[:3, :3]))), '斜めの affine には未対応'
    ix = [np.rint(inv[k, k] * w[k] + inv[k, 3]).astype(int) for k in range(3)]
    ok = [(x >= 0) & (x < vol.shape[k]) for k, x in enumerate(ix)]
    out = np.zeros((n, n, n), np.uint8)
    sub = vol[np.ix_(np.clip(ix[0], 0, vol.shape[0] - 1), np.clip(ix[1], 0, vol.shape[1] - 1),
                     np.clip(ix[2], 0, vol.shape[2] - 1))]
    out[np.ix_(ok[0], ok[1], ok[2])] = sub[np.ix_(ok[0], ok[1], ok[2])]
    return out


def sheet(R, axis, lut):
    """16×16 枚のタイル。タイル内は 列 = 残り 1 本目の軸の +、行 = 残り 2 本目の軸の −
    （矢状断なら 列 +y・行 −z。slice_metadata.json の col_axis / row_axis と同じ）。"""
    img = np.zeros((TILE * GRID, TILE * GRID, 4), np.uint8)
    for t in range(R.shape[axis]):
        s = np.take(R, t, axis=axis)[:, ::-1].T
        r, c = divmod(t, GRID)
        img[r * TILE:(r + 1) * TILE, c * TILE:(c + 1) * TILE] = lut[s]
    return img


def text(x, sep='、'):
    if not x: return ''
    if isinstance(x, list): return sep.join(str(i) for i in x if i)
    if isinstance(x, dict): return ' ／ '.join(f'{k}：{v}' for k, v in x.items())
    return str(x)


def main():
    vol, aff = read_nifti(os.path.join(REF, 'AAL3v1_1mm.nii.gz'))
    names = {}
    for line in open(os.path.join(REF, 'AAL3v1_1mm.nii.txt'), encoding='utf-8'):
        p = line.split()
        if len(p) >= 2: names[int(p[0])] = p[1]
    ja = {e['englishLabel']: e for e in json.load(open(os.path.join(REF, 'aal3_ja.json'), encoding='utf-8'))}
    present = [int(i) for i in np.unique(vol) if i]
    ids = [i for i in present if names.get(i) in ja]
    missing = sorted(set(ja) - {names[i] for i in ids})
    empty = sorted(n for i, n in names.items() if i not in present)
    print(f'区分 {len(ids)}（画像に無い番号: {", ".join(empty) or "なし"} / 解説だけあるもの: {", ".join(missing) or "なし"}）')

    # 一覧の並び：大分類の順、その中は番号順
    bases_by_group = {g: [] for g in GROUPS}
    for i in ids:
        e = ja[names[i]]; b, _ = split(names[i])
        assert e['category'] in bases_by_group, f'未知の大分類 {e["category"]}'
        if b not in bases_by_group[e['category']]: bases_by_group[e['category']].append(b)
    col = colors(bases_by_group)

    meta_path = os.path.join(ROOT, 'assets', 'slice_metadata.json')
    meta = json.load(open(meta_path, encoding='utf-8'))
    R = resample(vol, aff, meta)
    A = np.array(meta['affine'])

    # labels.json
    labels_path = os.path.join(ROOT, 'labels.json')
    labels = json.load(open(labels_path, encoding='utf-8'))
    labels = {k: v for k, v in labels.items() if v.get('atlas') != ATLAS}
    lut = np.zeros((256, 4), np.uint8)
    notes_aal = {}
    for g in GROUPS:
        for i in ids:
            name = names[i]; e = ja[name]; b, side = split(name)
            if e['category'] != g: continue
            c = col[b]; lut[i] = c + [255]
            vox = np.argwhere(R == i)
            if len(vox) == 0: raise SystemExit(f'{name}: ビューアの格子に 1 ボクセルも乗らない')
            ctr = vox.mean(0)
            near = vox[np.argmin(((vox - ctr) ** 2).sum(1))]
            w = A[:3, :3] @ near + A[:3, 3]
            side_ja = {'L': '左', 'R': '右'}.get(side, '')
            en = e['englishName'][:1].upper() + e['englishName'][1:]
            item = {'ja': side_ja + e['japaneseLabel'], 'ja_short': e['japaneseLabel'],
                    'en': ({'L': 'Left ', 'R': 'Right '}.get(side, '')) + en, 'en_short': en}
            if side: item['side'] = side
            item.update({'base': b, 'atlas': ATLAS, 'group': g, 'color': c,
                         'slice': {'x': round(float(w[0]), 2), 'y': round(float(w[1]), 2), 'z': round(float(w[2]), 2)}})
            labels[PREFIX + name] = item
            n = {'function': text(e.get('functionalRole')), 'network': text(e.get('network')),
                 'clinical': text(e.get('symptoms')), 'connects': text(e.get('connections')),
                 'refs': [r for r in (e.get('references') or []) if r]}
            notes_aal[PREFIX + name] = {k: v for k, v in n.items() if v}
    with open(labels_path, 'w', encoding='utf-8') as f:
        json.dump(labels, f, ensure_ascii=False, indent=2); f.write('\n')

    notes_path = os.path.join(ROOT, 'notes.json')
    notes = json.load(open(notes_path, encoding='utf-8'))
    notes[ATLAS] = notes_aal
    with open(notes_path, 'w', encoding='utf-8') as f:
        json.dump(notes, f, ensure_ascii=False, indent=1); f.write('\n')

    # 断面
    for plane, ax in (('sagittal', 0), ('coronal', 1), ('axial', 2)):
        p = meta['planes'][plane]
        assert p['normal_axis'] == 'xyz'[ax]
        rel = f'{plane}/label_atlas_{ATLAS}.webp'
        out = os.path.join(ROOT, 'assets', rel)
        Image.fromarray(sheet(R, ax, lut), 'RGBA').save(out, lossless=True, quality=100, method=6, exact=True)
        h = hashlib.sha256(open(out, 'rb').read()).hexdigest()[:8]
        p['atlas']['labels'][ATLAS] = f'{rel}?v={h}'
        print(rel, os.path.getsize(out) // 1024, 'KB')
    with open(meta_path, 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2); f.write('\n')

    # 3D
    items = []
    for g in GROUPS:
        for i in ids:
            name = names[i]
            if ja[name]['category'] != g: continue
            v, n, fc = region_mesh(vol == i, aff)
            items.append((PREFIX + name, col[split(name)[0]], v, n, fc))
    glb = os.path.join(ROOT, 'brain_aal3.glb')
    write_glb(glb, items)
    quantize_glb.quantize(glb)
    print('brain_aal3.glb', os.path.getsize(glb) // 1024, 'KB,', sum(len(x[2]) for x in items), '頂点')


if __name__ == '__main__':
    main()
