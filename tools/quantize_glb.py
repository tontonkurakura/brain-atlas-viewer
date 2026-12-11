#!/usr/bin/env python3
"""GLB の頂点を量子化して軽くする（KHR_mesh_quantization）。

    python tools/quantize_glb.py brain.glb brain_macro.glb ...

* 位置は int16。メッシュごとの外接箱の中心を原点に、**縦横高さ同じ倍率**で詰め、
  元の mm 座標に戻す平行移動と拡大をノードに持たせる（倍率を揃えるのは、
  法線が歪まないようにするため）。誤差はメッシュの大きさ / 65534 以下で、
  脳全体でも 0.003 mm 程度。
* 法線は int8（正規化）。
* 三角形の添字は、頂点が 65536 未満なら uint16 にする。
* 読む側は three.js の GLTFLoader がそのまま扱える（デコーダは要らない）。
  viewer.html は読み込んだあと float に戻して座標を焼き込むので、
  ほかのコードから見た形は量子化前と同じ。

すでに量子化済みのファイルは触らない。生成スクリプト（brainslice）で
作り直したときは、check_alignment を通してからこれをかける。
"""
import json
import struct
import sys

import numpy as np

EXT = 'KHR_mesh_quantization'
CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NC = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}


def read_glb(path):
    b = open(path, 'rb').read()
    magic, ver, total = struct.unpack('<III', b[:12])
    assert magic == 0x46546C67 and ver == 2, f'{path}: GLB 2.0 ではない'
    jl, jt = struct.unpack('<II', b[12:20])
    assert jt == 0x4E4F534A
    j = json.loads(b[20:20 + jl])
    off = 20 + jl
    bl, bt = struct.unpack('<II', b[off:off + 8])
    assert bt == 0x004E4942
    return j, b[off + 8:off + 8 + bl]


def write_glb(path, j, bin_):
    js = json.dumps(j, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    js += b' ' * (-len(js) % 4)
    bin_ += b'\0' * (-len(bin_) % 4)
    total = 12 + 8 + len(js) + 8 + len(bin_)
    with open(path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(js), 0x4E4F534A)); f.write(js)
        f.write(struct.pack('<II', len(bin_), 0x004E4942)); f.write(bin_)


def get(j, bin_, i):
    a = j['accessors'][i]
    v = j['bufferViews'][a['bufferView']]
    n = NC[a['type']]
    dt = np.dtype(CT[a['componentType']])
    stride = v.get('byteStride', 0) or dt.itemsize * n
    start = v.get('byteOffset', 0) + a.get('byteOffset', 0)
    raw = np.frombuffer(bin_, dtype=np.uint8, count=v['byteLength'], offset=v.get('byteOffset', 0))
    rows = np.lib.stride_tricks.as_strided(
        raw[start - v.get('byteOffset', 0):], shape=(a['count'], dt.itemsize * n), strides=(stride, 1))
    out = np.ascontiguousarray(rows).view(dt).reshape(a['count'], n)
    return out if n > 1 else out[:, 0]


def quantize(path):
    j, bin_ = read_glb(path)
    if EXT in j.get('extensionsUsed', []):
        print(f'{path}: 量子化済みなので飛ばす'); return
    if any(k in j for k in ('images', 'textures', 'skins', 'animations')):
        sys.exit(f'{path}: 画像・スキン・アニメーションを含む GLB は想定外')
    users = {}
    for ni, n in enumerate(j['nodes']):
        if 'mesh' in n: users.setdefault(n['mesh'], []).append(ni)

    out = bytearray(); views = []; accs = []

    def add(arr, comp, typ, target, stride=None, normalized=False, minmax=False):
        while len(out) % 4: out.append(0)
        data = np.ascontiguousarray(arr)
        n = NC[typ]
        if stride:   # 頂点属性は 4 バイト境界に揃える必要がある
            el = data.dtype.itemsize * n
            pad = np.zeros((len(data), stride), dtype=np.uint8)
            pad[:, :el] = data.reshape(len(data), -1).view(np.uint8).reshape(len(data), el)
            blob = pad.tobytes()
        else:
            blob = data.tobytes()
        view = {'buffer': 0, 'byteOffset': len(out), 'byteLength': len(blob), 'target': target}
        if stride: view['byteStride'] = stride
        views.append(view); out.extend(blob)
        acc = {'bufferView': len(views) - 1, 'componentType': comp, 'count': len(data), 'type': typ}
        if normalized: acc['normalized'] = True
        if minmax:
            d = data.reshape(len(data), n)
            acc['min'] = [int(x) if comp != 5126 else float(x) for x in d.min(0)]
            acc['max'] = [int(x) if comp != 5126 else float(x) for x in d.max(0)]
        accs.append(acc)
        return len(accs) - 1

    err = 0.0
    for mi, m in enumerate(j['meshes']):
        ns = users.get(mi, [])
        movable = len(ns) == 1 and not any(k in j['nodes'][ns[0]] for k in ('matrix', 'translation', 'rotation', 'scale'))
        pos = [get(j, bin_, p['attributes']['POSITION']).astype(np.float64) for p in m['primitives']]
        allp = np.concatenate(pos)
        lo, hi = allp.min(0), allp.max(0)
        c = (lo + hi) / 2
        s = float(max((hi - lo).max() / 2 / 32767, 1e-9))
        for p, P in zip(m['primitives'], pos):
            na = {}
            if movable:
                q = np.clip(np.round((P - c) / s), -32767, 32767).astype(np.int16)
                err = max(err, float(np.abs(q * s + c - P).max()))
                na['POSITION'] = add(q, 5122, 'VEC3', 34962, stride=8, minmax=True)
            else:
                na['POSITION'] = add(P.astype(np.float32), 5126, 'VEC3', 34962, minmax=True)
            for k, ai in p['attributes'].items():
                if k == 'POSITION': continue
                v = get(j, bin_, ai)
                if k == 'NORMAL' and v.dtype == np.float32:
                    nv = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)
                    na[k] = add(np.clip(np.round(nv * 127), -127, 127).astype(np.int8),
                                5120, 'VEC3', 34962, stride=4, normalized=True)
                else:
                    a = j['accessors'][ai]
                    na[k] = add(v, a['componentType'], a['type'], 34962,
                                normalized=a.get('normalized', False))
            p['attributes'] = na
            if 'indices' in p:
                idx = get(j, bin_, p['indices'])
                if idx.max() < 65536 and idx.dtype != np.uint16:
                    p['indices'] = add(idx.astype(np.uint16), 5123, 'SCALAR', 34963)
                else:
                    a = j['accessors'][p['indices']]
                    p['indices'] = add(idx, a['componentType'], 'SCALAR', 34963)
        if movable:
            nd = j['nodes'][ns[0]]
            nd['translation'] = [float(x) for x in c]
            nd['scale'] = [s, s, s]

    j['accessors'] = accs
    j['bufferViews'] = views
    j['buffers'] = [{'byteLength': len(out)}]
    j['extensionsUsed'] = sorted(set(j.get('extensionsUsed', [])) | {EXT})
    j['extensionsRequired'] = sorted(set(j.get('extensionsRequired', [])) | {EXT})
    before = len(open(path, 'rb').read())
    write_glb(path, j, bytes(out))
    after = len(open(path, 'rb').read())
    print(f'{path}: {before/1e6:.2f} MB -> {after/1e6:.2f} MB（位置の最大誤差 {err:.4f} mm）')


if __name__ == '__main__':
    for f in sys.argv[1:]:
        quantize(f)
