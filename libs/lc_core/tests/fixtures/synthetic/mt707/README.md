# MT707/MT708 sintetis

Belum ada sampel MT707 nyata (lihat Risks di plan), jadi layout diasumsikan sama dengan
MT700 BRI: baris `Message type: MT707` lalu blok `NN: Nama Field`. Pasangan MT707+MT708
memakai baris pemisah `----SWIFT_MT70x----n/m----`. Semua nilai fiktif dan mengacu ke
`../mt700/base.txt` (nomor LC SYNLC0001).

Setiap file berisi satu amandemen dengan 26E = 1. Test mengganti nomornya lewat helper
`tests/unit/amend/fixtures.py`, sehingga satu file bisa dipakai sebagai amandemen ke-N.

| File | Isi |
|---|---|
| `increase_32b.txt` | 32B kenaikan USD 1.000 (AE8) |
| `decrease_33b_to_zero.txt` | 33B penurunan sebesar nilai LC, sehingga nilai menjadi 0 |
| `increase_32b_other_currency.txt` | 32B dengan mata uang berbeda |
| `change_44c.txt` | 44C diganti dan melewati 31D v0 |
| `change_31d.txt` | 31D diganti (tanggal dan tempat) |
| `new_expiry_31e.txt` | 31E format lama: tanggal baru, tempat tetap |
| `change_48.txt` | 48 diganti, sedangkan 47A "NOTWITHSTANDING FIELD 48" tidak diubah |
| `change_41a.txt` | 41A menggantikan 41D (opsi huruf lain) |
| `beneficiary_sr2026.txt` | 59N/59S/59T/59R pada LC format lama (AE11) |
| `applicant_address_only.txt` | 50S saja (perubahan pihak sebagian) |
| `delete_missing_47b.txt` | `/DELETE/` atas teks yang tidak ada (AE12) |
| `delete_wrapped_47b.txt` | `/DELETE/` klausul 47A dengan pemenggalan baris, huruf, dan penanda berbeda |
| `delete_address_47b.txt` | `/DELETE/` klausul alamat beneficiary di 47A |
| `replace_invoice_46b.txt` | `/DELETE/` + `/ADD/` klausul invoice (tautan `menggantikan`) |
| `add_invoice_46b.txt` | `/ADD/` invoice kedua tanpa menghapus yang lama |
| `repall_45b.txt` | `/REPALL/` 45B |
| `narrative_without_code_47b.txt` | 47B tanpa kode `/ADD/`, `/DELETE/`, atau `/REPALL/` |
| `cancel.txt` | 23S CANCEL dengan 44C sesudahnya |
| `narrative_72z_unknown_tag.txt` | 72Z naratif dan tag tak dikenal 99Z |
| `mt708_continuation_47b.txt` | MT707 + MT708: 47B `/ADD/` berlanjut di MT708 |
