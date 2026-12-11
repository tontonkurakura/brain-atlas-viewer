# AAL3 の元データ

`tools/build_aal3.py` が読む。ビューア（viewer.html）は直接は読まない。

| ファイル | 中身 | 出どころ |
|---|---|---|
| `AAL3v1_1mm.nii.gz` | AAL3 v1 のラベル画像。1 mm、181×217×181、uint8、MNI 空間 | 旧ブログ版アトラス（tonkura-blog）の `public/data/brain/atlas/AAL3/`。元は GIN の配布物 |
| `AAL3v1_1mm.nii.txt` | 番号と区分名の表（170 件。`Cingulate_Ant_*` と `Thalamus_*` は v1 で細分されたため画像には無い） | 同上 |
| `aal3_ja.json` | 166 区分の日本語名・大分類・機能・ネットワーク・症候・主な結合・文献 | 旧ブログ版の `AAL3_Jap.json`。中身は手を入れていない |

- 出典：Rolls ET, Huang C-C, Lin C-P, Feng J, Joliot M. Automated anatomical labelling
  atlas 3. NeuroImage 206, 116189 (2020)
- **v1 の配布物にはライセンスの記載が無い。**配布元（https://www.gin.cnrs.fr/en/tools/aal/）
  によれば、GNU GPL の文言が加わったのは AAL3v2 から。LICENSE.md の「確認できていないこと」を参照
