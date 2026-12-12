# Sampel 01: selisih sheet "MT 700" dengan hasil parse PDF

Bahan review golden v0 sampel 01 (U13). Dokumen ini membandingkan kolom contoh di sheet
"MT 700" spreadsheet Mapping Rules dengan field hasil parse PDF SWIFT sampel 01. Isinya hanya
nomor tag dan jenis selisih. Nilai, nama pihak, nomor LC, dan nominal sengaja tidak dicantumkan
karena dokumen ini ikut di-commit.

Acuan golden adalah PDF. Sheet adalah salinan manual, jadi selisih di bawah tidak dianggap
kesalahan parser.

Setiap butir sudah dicek dengan membandingkan isi sheet dengan field terparse
(`parse_messages`), per tag, setelah spasi berlebih dirapikan.

## Tag yang hanya ada di salah satu sumber

| Tag | Selisih |
|---|---|
| 39A | Sheet berisi toleransi nominal, PDF tidak memuat field 39A sama sekali. |
| 57A / 57D | Sheet menulis opsi 57A, PDF memuat 57D (nama bank dalam teks bebas, bukan BIC). |
| 42M | Sheet mencantumkan baris 42M dengan isi hanya spasi, PDF tidak memuat 42M. |
| 41A / 41D | Sheet memberi label gabungan "41A or 41D", PDF memuat 41D. Isinya sama. |

## Tag yang ada di kedua sumber dengan isi berbeda

| Tag | Jenis selisih |
|---|---|
| 32B | Format nominal: PDF memakai koma desimal SWIFT di akhir nominal, sheet tanpa koma. Nilainya sama. |
| 57 | Di sheet, dua kata nama bank tergabung tanpa spasi (selain beda opsi 57A/57D di atas). |
| 71D | Salah ketik di sheet: spasi bergeser satu huruf sehingga dua kata terpotong di tempat yang salah. |
| 46A | Di sheet, dua pasang kata tergabung tanpa spasi (satu di klausul B/L, satu di klausul packing list). |
| 47A | Di sheet, satu pasang kata tergabung tanpa spasi, dua spasi setelah koma hilang, dan titik di akhir field tidak ada. |
| 78 | Di sheet, dua pasang kata tergabung tanpa spasi dan titik di akhir field tidak ada. |
| 42C | Titik di akhir field ada di PDF, tidak ada di sheet. |
| 27 | Format: sheet memakai label "Number:" dan "Total:", PDF menulis nomor urut dan total dengan pemisah garis miring saja. |
| 31D | Sheet memecah tanggal dan tempat expiry ke dua baris, PDF menuliskannya dalam satu nilai. Isinya sama. |
| 50 | Hanya beda spasi di akhir baris. Isinya sama. |

## Tag yang identik

20, 31C, 40A, 40E, 42A, 43P, 43T, 44C, 44E, 44F, 45A, 48, 49, 59. Isi 41D di PDF juga sama dengan
baris "41A or 41D" di sheet.

Field SR2026 (50N/S/T/P/R, 59N/S/T/P/R) di sheet masih bertanda "digunakan setelah go-live SWIFT
SR2026" dan tidak dibandingkan.
