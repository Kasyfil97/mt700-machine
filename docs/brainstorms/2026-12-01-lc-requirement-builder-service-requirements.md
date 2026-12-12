---
date: 2026-12-01
topic: lc-requirement-builder-service
---

# Service FastAPI untuk Tahap 1–2: LC Efektif dan JSON Requirement per Dokumen

## Summary

Service FastAPI menerima PDF Copy SWIFT Incoming (MT700/MT701 dan MT707), lalu menyusun LC efektif berversi yang menyimpan asal-usul setiap nilai. Dari LC efektif tersebut, service menghasilkan satu JSON requirement untuk setiap klausul 46A yang meminta Invoice, Bill of Lading, atau Certificate of Origin. Semua knowledge disimpan di file YAML berversi, termasuk sinonim dokumen dan mapping dokumen → tag yang diturunkan dari spreadsheet Mapping Rules BRI.

---

## Problem Frame

Saat ini examiner membaca MT700 secara manual, lalu mencocokkan setiap dokumen presentasi dengan syarat LC. Catatan pemeriksaan di sampel menunjukkan jenis temuan yang berulang, misalnya dokumen kurang lengkap, unit price yang tidak konsisten, dan dokumen yang diminta 46A tetapi tidak dipresentasikan. Desain sistem validasi ("Desain Sistem Validasi Dokumen Trade Finance Berbasis LC") membagi pemeriksaan menjadi enam tahap. Tahap 3–6 (ekstraksi dokumen serta cek vertikal dan horizontal) membutuhkan daftar syarat per dokumen yang konsisten dan bisa diaudit. Daftar itu belum ada. Saat ini pengetahuannya tersebar di kepala examiner dan di spreadsheet yang belum bisa dieksekusi mesin.

Format LC di sampel juga tidak seragam. Penandaan butir 46A/47A berbeda antar-bank penerbit, sebagian LC berlanjut ke MT701, dan isi sebuah field sering dipindahkan ke 47A (misalnya "ADD SEE 47A").

Ada tekanan waktu. Spreadsheet MT700 menandai field Sequence A/B baru (50N/50S/50T/50P/50R dan 59N/…/59R) sebagai efektif mulai Desember 2026 setelah SWIFT SR2026. Karena itu parser harus mengenali format lama dan format baru sekaligus, termasuk LC lama yang diamandemen dengan format baru.

---

## Key Decisions

- **Knowledge base di YAML, bukan DB, dan dipisah menjadi dua bagian.** Rule set (mapping dokumen → tag, teks aturan, sitasi) dipilih berdasarkan tanggal terbit LC, sehingga LC lama tetap diperiksa dengan aturan lama. Knowledge ekstraksi (sinonim, pola kata kunci, normalisasi, prompt) selalu memakai versi aktif terbaru, sehingga perbaikan kamus juga berlaku untuk LC lama. Review perubahan dilakukan lewat git (pull request), bukan lewat maker-checker di aplikasi.
- **Tahap 1 dan Tahap 2 diekspos terpisah, ditambah satu alur gabungan.** Tahap 2 bisa menerima LC efektif dalam bentuk JSON. Dengan begitu, hasil parsing yang salah bisa dikoreksi manusia lalu diproses ulang, dan Tahap 2 bisa diuji tanpa PDF.
- **Input hanya PDF Copy SWIFT Incoming BRI yang memiliki text layer.** Format inilah yang dipakai di kesepuluh sampel, termasuk MT701 yang ikut dalam PDF yang sama. Teks MT mentah dan PDF hasil scan tidak didukung di versi ini.
- **MT707 dirancang penuh dengan event sourcing, tetapi belum diverifikasi terhadap PDF MT707 nyata.** MT700 adalah versi 0, dan setiap amandemen diterapkan berurutan sebagai snapshot. Layout PDF MT707 masih asumsi (lihat Dependencies / Assumptions).
- **Status penerimaan amandemen dikirim oleh pemanggil, dan amandemen pending menghasilkan kandidat kumulatif.** PDF tidak memuat status UCP 600 pasal 10. Karena penerimaan dinilai per amandemen, setiap prefix amandemen pending menjadi satu kandidat LC efektif.
- **Rule dulu, LLM sebagai fallback terbatas, untuk 46A maupun 47A.** Sinonim dan pola kata kunci YAML dicoba lebih dulu. LLM hanya mengklasifikasikan klausul yang tidak cocok atau ambigu, dengan pilihan jawaban terbatas. Jika LLM ragu atau tidak tersedia, klausul diberi flag review.
- **Hanya Invoice, B/L (bukan charter party), dan CoO yang dipetakan.** Ketiga dokumen inilah yang punya aturan internal BRI di spreadsheet. Charter party B/L (UCP 600 pasal 22) memakai aturan yang berbeda dengan B/L biasa (pasal 20), sehingga diperlakukan sebagai dokumen tidak didukung. Dokumen lain di 46A juga dilaporkan sebagai tidak didukung, tanpa JSON.

---

## Requirements

**Input dan parsing PDF**

- R1. Service menerima PDF Copy SWIFT Incoming BRI yang berisi MT700 (beserta MT701 di PDF yang sama, dipisahkan baris `----------SWIFT_MT70x------n/m------`) atau MT707 (beserta MT708 jika ada).
- R2. Header dan footer halaman BRI (nama bank, cabang, nomor referensi, nomor halaman) dibuang sebelum parsing, sehingga nilai field yang terpotong pergantian halaman tersambung kembali.
- R3. Setiap blok `NN: Nama Field` diparse menjadi tag dan nilai mentah, lalu dinormalisasi: tanggal `yymmdd` menjadi ISO, 32B/33B menjadi currency dan desimal (koma sebagai pemisah desimal), 31D menjadi tanggal dan tempat, 39A menjadi toleransi plus/minus.
- R4. Parser mengenali field Applicant/Beneficiary format lama (50, 59) maupun format SR2026 (50N, 50S, 50T, 50P, 50R dan 59N, 59S, 59T, 59P, 59R). Keduanya dinormalisasi ke satu model applicant/beneficiary kanonik (nama, alamat, kota, kode pos, negara).
- R5. Nilai 45A, 46A, dan 47A yang muncul di MT700 dan MT701 digabung sesuai urutan field 27 sebelum klausulnya dipecah.
- R6. PDF tanpa text layer, atau yang tidak memuat MT700/MT707, ditolak dengan alasan yang jelas.
- R7. Upload PDF diperkeras: ada batas ukuran file dan jumlah halaman, verifikasi magic-byte PDF, timeout parsing per request, penolakan PDF terenkripsi atau yang mengandung JavaScript, dan file tidak disimpan setelah request selesai.

**LC efektif dan amandemen**

- R8. MT700 (beserta MT701) menjadi versi 0. Setiap MT707 diubah menjadi daftar operasi per field, lalu diterapkan berurutan menurut nomor amandemen (26E). Setiap versi disimpan sebagai snapshot.
- R9. Operasi yang didukung: penggantian nilai (misalnya 31E, 44C, 39A, 44E/44F), penambahan nilai lewat 32B dan pengurangan lewat 33B, `/ADD/`, `/DELETE/`, dan `/REPALL/` pada 45B/46B/47B, serta pembatalan lewat 23S `CANCEL`. Operasi pada applicant/beneficiary menargetkan model kanonik (R4), apa pun format tag di LC dan amandemennya.
- R10. Setiap nilai di LC efektif menyimpan asal-usulnya: versi 0, amandemen nomor tertentu, klausul 47A tertentu (R15), atau koreksi manual (R38).
- R11. Pemanggil dapat mengirim status penerimaan per amandemen (accepted, pending, rejected). Amandemen tanpa status dianggap pending.
- R12. Amandemen accepted selalu diterapkan. Jika ada k amandemen pending, service menghasilkan k+1 kandidat LC efektif secara kumulatif berurutan: tanpa amandemen pending, dengan pending pertama, dengan dua pending pertama, dan seterusnya.
- R13. Jika amandemen yang lebih baru berstatus accepted sementara amandemen yang lebih lama masih pending atau rejected, hasilnya diberi flag review.
- R14. Kondisi yang tidak bisa diputuskan secara pasti tidak ditebak, tetapi diberi flag review. Contohnya nomor amandemen yang loncat atau ganda, `/DELETE/` yang teks targetnya tidak ditemukan, perubahan yang ditulis sebagai narasi di 72Z, dan klausul yang saling bertentangan setelah amandemen.
- R15. Jika klausul 47A merujuk, melanjutkan, atau menimpa sebuah tag (misalnya "SEE 47A", "F47A", "CONTINUATION OF FIELD", "NOTWITHSTANDING FIELD", atau pernyataan toleransi), klausul itu ditautkan ke nilai tag tersebut dengan asal-usul "47A klausul N", dan poin cek yang terdampak diberi flag `perlu_review`. Pola pengenalnya disimpan di YAML.
- R16. Sanity check ringan menghasilkan peringatan, bukan penolakan. Contohnya expiry (31D) lebih awal dari latest shipment (44C), atau nilai LC tidak positif.

**JSON requirement per dokumen**

- R17. Versi rule set dipilih berdasarkan tanggal penerbitan LC (31C) dan applicable rules (40E). Knowledge ekstraksi selalu memakai versi aktif terbaru.
- R18. Field 46A dan 47A dipecah menjadi klausul dengan mengenali empat konvensi yang ada di sampel: butir `+`, item bernomor (`1.`, `1/`, `+1.`) dengan baris pemisah `.`, `+` di setiap baris (item baru hanya dimulai oleh `+` tunggal atau `+N.`), dan teks tanpa penanda. Jika batas item tidak bisa dipastikan, seluruh field diberi flag `perlu_review`.
- R19. Setiap klausul 46A dicocokkan ke jenis dokumen lewat sinonim YAML, termasuk jumlah original/copy dan penerbit yang disyaratkan. Kecocokan hanya dihitung jika sinonim cocok dengan judul dokumen di klausul (frasa nomina di awal), bukan dengan dokumen lain yang disebut di dalam klausul.
- R20. Klausul 46A yang tidak cocok dengan sinonim, atau yang cocok dengan lebih dari satu jenis dokumen, dikirim ke LLM dengan pilihan jawaban terbatas: kode dokumen yang didukung, `TIDAK_DIDUKUNG`, atau `TIDAK_TAHU`. Jawaban `TIDAK_TAHU` atau dengan keyakinan rendah diberi flag `perlu_review`.
- R21. Klausul yang meminta charter party B/L (memuat "CHARTER PARTY") tidak dipetakan ke kode B/L, tetapi dilaporkan di daftar tidak didukung. Klausul 47A yang menyatakan charter party B/L dapat diterima juga tercatat di daftar tersebut.
- R22. Setiap klausul 47A dicocokkan lebih dulu dengan pola kata kunci YAML yang menyebut jenis dokumen ("B/L", "INVOICE", "CERTIFICATE OF ORIGIN") atau semua dokumen ("ALL DOCUMENTS", "DOCUMENTS ISSUED"). Klausul yang tidak cocok dikirim ke LLM dengan pilihan jawaban dan aturan flag yang sama seperti R20, ditambah pilihan "semua dokumen".
- R23. Teks klausul dikirim ke LLM sebagai data yang dibatasi delimiter. Jawaban LLM divalidasi ketat terhadap pilihan yang diizinkan, dan jawaban di luar itu diperlakukan sebagai `TIDAK_TAHU` dengan flag `perlu_review`. Klausul tidak pernah hilang dari output hanya karena jawaban LLM.
- R24. Setiap klausul 46A yang terpetakan ke dokumen yang didukung (satu instance dokumen) mendapat satu JSON, dengan kunci kode dokumen ditambah indeks klausul. JSON ini memuat klausul 46A asal, klausul 47A yang berlaku, dan daftar poin cek sesuai mapping.
- R25. Setiap poin cek memuat: nama item, tag LC sumber, nilai dari LC efektif beserta asal-usulnya, wajib/kondisi, jenis cek, teks aturan, kondisi "to be rejected", dan dasar pasal (UCP/ISBP).
- R26. Untuk item yang aturannya berbeda antara "disebut khusus di LC" dan "tidak disebut khusus di LC", service menentukan kasusnya dengan pola kata kunci YAML. Pola dicocokkan ke klausul 46A dokumen itu dan semua klausul 47A yang ditautkan ke dokumen tersebut, termasuk klausul untuk semua dokumen. Contohnya kata "MANUALLY SIGNED" untuk item tanda tangan invoice.
- R27. Tag wajib yang tidak ada di LC efektif diberi status `tag_tidak_ada`.
- R28. Dokumen di 46A yang tidak didukung dilaporkan dalam daftar terpisah beserta klausul aslinya.
- R29. Cek kelengkapan menghasilkan ringkasan. Setiap klausul 46A harus berstatus terpetakan, tidak didukung, atau perlu review. Setiap klausul 47A harus berstatus diterapkan, tidak berlaku, atau perlu review. Klausul 47A yang belum terklasifikasi ditautkan ke semua dokumen secara default. Semua tag wajib harus terisi atau ditandai.
- R30. Output yang memuat satu atau lebih item `perlu_review` diberi status kelengkapan di level atas (belum lengkap), supaya konsumen tidak memperlakukannya sebagai final.
- R31. Jika ada beberapa kandidat LC efektif (R12), setiap instance dokumen mendapat requirement untuk masing-masing kandidat.

**Knowledge base YAML**

- R32. Knowledge base terdiri dari dua bagian. Bagian rule set (mapping dokumen → tag, teks aturan, sitasi) berversi dan setiap versinya memuat metadata: nomor versi, tanggal berlaku dari–sampai, status, dan penyetuju. Bagian knowledge ekstraksi berisi sinonim dokumen, pola kata kunci (judul dokumen, rujukan 47A, "disebut khusus di LC"), aturan normalisasi dasar, dan template prompt LLM.
- R33. Mapping awal Invoice, B/L, dan CoO disusun dari sheet "Rules", "Invoice", "Bill of Lading", dan "Certificate of Origin" di spreadsheet Mapping Rules, dan setiap entri menyimpan rujukan ke baris sumbernya. Sitasi pasal UCP 600/ISBP, serta tag untuk baris yang kolom "Field in LC"-nya kosong, disusun manual oleh trade ops dari sumber UCP/ISBP dan diberi penanda "disusun manual" di YAML.
- R34. Knowledge base divalidasi terhadap skema saat dimuat. Versi yang tidak valid tidak dimuat, dan versi aktif sebelumnya tetap berjalan.
- R35. Knowledge base bisa dimuat ulang tanpa restart. Pemrosesan yang sedang berjalan tetap memakai versi saat ia dimulai.

**API, keamanan, dan jejak audit**

- R36. Service menyediakan tiga alur: Tahap 1 (PDF ke LC efektif), Tahap 2 (LC efektif ke requirement per dokumen), dan gabungan (PDF ke requirement per dokumen).
- R37. Tahap 2 menerima LC efektif dalam bentuk JSON, termasuk yang sudah dikoreksi manusia. Input ini divalidasi terhadap skema dan dibatasi ukurannya.
- R38. Nilai yang dikoreksi manusia memakai asal-usul `koreksi_manual` dengan identitas pengedit, waktu, dan nilai hasil parsing semula. Output menyatakan apakah Tahap 2 menerima output parser atau LC yang sudah dikoreksi.
- R39. Pemanggil diautentikasi lewat mekanisme standar service bank. Setiap alur punya peran pemanggil yang diizinkan, dan kegagalan otorisasi dicatat di log audit.
- R40. Jika LLM tidak tersedia, service tetap merespons. Klausul yang butuh LLM diberi flag `perlu_review`.
- R41. Setiap output mencatat versi rule set, versi knowledge ekstraksi, versi parser, model serta versi prompt LLM yang dipakai, identitas pemanggil, request ID, dan hash input.
- R42. Log aplikasi tidak memuat isi LC lengkap. Lokasi penyimpanan snapshot, enkripsinya, dan masa retensinya ditetapkan.

---

## Acceptance Examples

- AE1. LC sampel tanpa amandemen
  - **Covers:** R19, R24, R28, R29
  - **Given:** PDF sampel 01 (ELC0022260004610). Field 46A-nya meminta commercial invoice, weight memo/packing list, certificate of origin, B/L, phytosanitary, fumigation, dan ISPM 15.
  - **Then:** Ada tiga JSON (Invoice, B/L, CoO). Packing list, phytosanitary, fumigation, dan ISPM 15 masuk daftar tidak didukung beserta klausulnya.
- AE2. Field yang terpotong pergantian halaman
  - **Covers:** R2
  - **Given:** Di sampel 01, nilai field 50 (Applicant) terpotong header halaman BRI.
  - **Then:** Nilai field 50 tersambung utuh ("JIASHAN NEW TIANMA WOOD CO.,LTD …") tanpa teks header bank.
- AE3. Konvensi penandaan butir yang berbeda
  - **Covers:** R18
  - **Given:** 46A sampel 05 tanpa penanda, sampel 06 bernomor `1.` dengan baris `.`, sampel 07 bernomor `1/`, dan sampel 08 dengan `+` di setiap baris.
  - **Then:** Keempat sampel terpecah menjadi klausul per dokumen yang sama dengan penomoran aslinya, tanpa fragmen per baris. Jika batasnya tidak pasti, field diberi flag `perlu_review`.
- AE4. LC yang berlanjut ke MT701
  - **Covers:** R1, R5
  - **Given:** Di sampel 08, 47A muncul di MT700 dan berlanjut di MT701 (item 12–17).
  - **Then:** 47A efektif berisi semua item secara berurutan, dan klausul yang terpotong di perbatasan MT700/MT701 tersambung utuh.
- AE5. Charter party B/L
  - **Covers:** R21
  - **Given:** 46A sampel 06 meminta "CLEAN ON BOARD BILLS OF LADING … MARKED FREIGHT PAYABLE AS PER CHARTER PARTY".
  - **Then:** Tidak ada JSON B/L untuk klausul itu. Klausul tersebut masuk daftar tidak didukung sebagai charter party B/L.
- AE6. Dua dokumen sejenis
  - **Covers:** R24
  - **Given:** 46A sampel 07 meminta CoO dari surveyor independen (item 6) dan copy e-CoO Form D (item 7).
  - **Then:** Ada dua JSON CoO, masing-masing dengan klausul 46A asalnya sendiri.
- AE7. Isi field yang dipindahkan ke 47A
  - **Covers:** R15
  - **Given:** Field 59 sampel 01 berisi "PT FORTUNE FOREST / ADD SEE 47A", dan alamat beneficiary ada di 47A.
  - **Then:** Nilai beneficiary di LC efektif ditautkan ke klausul 47A tersebut dengan asal-usul "47A klausul N", dan poin cek issuer/exporter diberi flag `perlu_review`.
- AE8. Penambahan nilai LC
  - **Covers:** R9, R10
  - **Given:** 32B di MT700 bernilai USD 26.117, lalu amandemen #1 (accepted) memuat 32B USD 1.000.
  - **Then:** Nilai efektif USD 27.117, dengan asal-usul "versi 0 + amandemen #1".
- AE9. Beberapa amandemen pending
  - **Covers:** R11, R12, R31
  - **Given:** Amandemen #1 mengubah 44C dan amandemen #2 mengubah 31D. Pemanggil tidak mengirim status.
  - **Then:** Ada tiga kandidat: v0, v0+#1, dan v0+#1+#2. Setiap instance dokumen mendapat requirement untuk ketiganya.
- AE10. Status amandemen tidak berurutan
  - **Covers:** R13
  - **Given:** Amandemen #2 accepted, sedangkan amandemen #1 pending.
  - **Then:** Hasilnya diberi flag review.
- AE11. Amandemen format baru pada LC format lama
  - **Covers:** R4, R9
  - **Given:** MT700 memakai field 59, lalu MT707 setelah go-live SR2026 mengubah beneficiary lewat 59N/59S.
  - **Then:** LC efektif hanya memuat satu beneficiary, yaitu nilai dari amandemen, dengan asal-usul amandemen tersebut.
- AE12. `/DELETE/` tanpa target
  - **Covers:** R14
  - **Given:** Amandemen `/DELETE/` pada 47A merujuk teks yang tidak ada di 47A.
  - **Then:** 47A tidak diubah, dan amandemen tersebut diberi flag review.
- AE13. Klausul 47A yang berlaku untuk semua dokumen
  - **Covers:** R22, R26
  - **Given:** 47A memuat "DOCUMENTS ISSUED EARLIER THAN L/C ISSUING DATE ARE NOT ACCEPTABLE".
  - **Then:** Klausul tersebut terpetakan lewat pola kata kunci tanpa memanggil LLM, lalu tercantum di setiap JSON Invoice, B/L, dan CoO.
- AE14. Jawaban LLM di luar pilihan
  - **Covers:** R23
  - **Given:** Sebuah klausul 46A berisi instruksi yang membuat LLM menjawab di luar pilihan yang diizinkan.
  - **Then:** Jawaban tersebut diperlakukan sebagai `TIDAK_TAHU`, klausul diberi flag `perlu_review`, dan tetap muncul di output.

---

## Success Criteria

- Kesepuluh PDF sampel di `documents/Sampel Dokumen Eksplorasi/` terparse tanpa tag yang tidak dikenali.
- LC efektif sampel 01 sama dengan golden JSON yang disusun dari PDF dan direview examiner. Sheet "MT 700" hanya dipakai sebagai referensi, dan selisih yang sudah diketahui dicatat: 39A tidak ada di PDF, sheet menulis 57A padahal PDF memakai 57D, ada salah ketik di 71D/57, dan format 32B berbeda.
- Setiap klausul 46A dan 47A di kesepuluh sampel berakhir dengan status yang jelas (R29). Tidak ada klausul yang hilang tanpa jejak.
- JSON Invoice, B/L, dan CoO sampel 01 memuat setiap item sheet "Rules" untuk dokumen tersebut beserta rujukan barisnya, dan pilihan kasus "disebut khusus" (R26) sesuai dengan isi LC.
- Setiap discrepancy Invoice, B/L, atau CoO di catatan examiner sampel bisa ditelusuri ke minimal satu poin cek di JSON.
- Seorang examiner mereview JSON kesepuluh sampel dan tidak menemukan aturan yang bertentangan dengan LC.
- Tim trade ops dapat membaca dan mereview file YAML mapping dokumen → tag tanpa membaca kode.

---

## Scope Boundaries

- Tahap 3–6 (ekstraksi dokumen presentasi, cek vertikal, cek horizontal, laporan examiner) di luar scope. Output service ini hanya berisi syarat, bukan hasil pemeriksaan.
- Kondisi "to be rejected" dibawa sebagai teks aturan dan belum dieksekusi.
- Input teks MT mentah dan PDF scan (OCR) tidak didukung.
- Mapping rinci untuk dokumen selain Invoice, B/L, dan CoO tidak dibuat, termasuk charter party B/L (UCP 600 pasal 22), yang muncul di sampel 06, 07, 08, dan 10.
- Sanctions screening dari desain awal ditunda karena belum ada sumber daftar sanksi.
- DB, UI admin, dan maker-checker di dalam aplikasi digantikan oleh YAML dan review git.

---

## Dependencies / Assumptions

- Layout PDF MT701 sudah terverifikasi di sampel 05 dan 08: berada di PDF yang sama, memakai layout `NN: Nama Field`, dan dipisahkan baris `----------SWIFT_MT70x------n/m------`.
- Layout PDF MT707 diasumsikan sama dengan MT700. Asumsi ini belum terverifikasi karena belum ada sampel, sehingga pengujian amandemen memakai fixture sintetis. Format MT708 juga belum terverifikasi.
- Tampilan field SR2026 Sequence A/B di PDF Copy SWIFT BRI belum pernah dilihat karena semua sampel memakai format lama.
- Mengirim isi LC ke LLM harus diizinkan kebijakan data bank untuk provider yang dipilih.

---

## Outstanding Questions

**Deferred to Planning**

- Provider dan model LLM mana yang dipakai, dan bagaimana LLM dijalankan (API eksternal atau model internal bank)?
- Bagaimana cara memastikan urutan amandemen jika beberapa PDF MT707 dikirim dalam satu request?
- Apakah pola kata kunci "disebut khusus di LC" (R26) cukup akurat, atau perlu LLM fallback juga? Akurasinya perlu diukur pada sampel.
- Mekanisme autentikasi dan model peran mana yang diwajibkan standar platform bank (R39)?
- Di mana snapshot disimpan, dan berapa masa retensi serta persyaratan enkripsinya (R42)?

---

## Sources

- Desain sistem: dokumen "Desain Sistem Validasi Dokumen Trade Finance Berbasis LC" (Claude Docs), bagian Tahap 1 dan Tahap 2.
- `documents/Mapping Rules & Field MT 700 - Contoh ELC0022260004610.xlsx`: sheet "Rules" (aturan item per dokumen), "MT 700" (definisi field dan contoh), "Document List", "Invoice", "Bill of Lading", dan "Certificate of Origin".
- `documents/Sampel Dokumen Eksplorasi/`: sepuluh LC sampel (PDF Copy SWIFT Incoming MT700, dengan MT701 di sampel 05 dan 08) beserta catatan pemeriksaan examiner.
- `documents/UCP 600.pdf`, `documents/International Standard Banking Practice 2013.pdf`, `documents/us7m - guidebook swift 7xx.pdf`.
