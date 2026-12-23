# Gold Scalper — bot XAUUSD + BTCUSD demo Exness MT5

Bot scalping agresif demo: data candle/tick langsung dari Exness
XAUUSDm via mt5direct, selalu open posisi saat START (arah dianalisis
dulu). Emas 23 Des 2026 21:14 WIB kembali always-open atas perintah
Junes: flat langsung open arah voting16 (tren M15 ikut vote), tanpa
gate selective/anti-chase/cooldown/stabil; lot 0,10, SL 2xATR5,
TP 0,75xATR5, lock lambat +0,25 setelah gerak 0,40xATR5, layer maks
1 leg 0,05 sesudah 10 menit, time-exit 10 jam. EA PINTAR V2 LIVE DEMO emas (ACC Junes 22 Des 2026 17:30 WIB,
lot 0,05): arah skor konsensus 7 expert + ridge beku (ea_v2.py +
ea_v2_model.json, bar selesai saja), SL 3,5xATR5, TP 4,5xATR5 adaptif
rezim, kunci +0,1125xATR5 setelah gerak 0,15xATR5 + trailing
0,55->0,25xATR5, invalidasi dini >=10m, time-exit 120m; posisi lama
tetap level lamanya. Bukti: menang 17/17 kondisi rezim data asli vs EA
lama, tapi edge absolut belum terbukti (PF realistis ~1,04). Tujuan profit (Junes 18 Des 2026
23:35 WIB): profit sebanyak-banyaknya — tidak ada target/cap/halt
20-50% dan tidak ada kode sengaja loss setelah profit menyentuh
persentase modal tertentu. Mode WINRATE-75 (18 Des 2026, perintah
Junes): emas lama SL 2xATR5 + TP 1,5xATR5 + kunci +0,1xATR5 setelah gerak 0,2xATR5 (diganti EA v2 di atas untuk entry baru);
BTC kandidat (ACC Junes 19 Des 2026): SL 4xATR5 + TP 1,5xATR5 + kunci
profit +0,25xATR5 setelah gerak 0,5xATR5 (entry BTC baru saja; posisi
terbuka tidak diubah). Time-exit 10 jam. Revisi v2 emas (trigger 0,3/lock 0,2/SL cap 10 poin)
DICABUT 18 Des 21:02 WIB atas perintah Junes "Jangan langsung
terapkan" — belum di-ACC, tidak dipakai.
RISIKO EKOR: 1 SL penuh ~15 poin, lot 0,05 ~Rp1,4jt,
menghapus banyak kemenangan kecil; belum terbukti live 100 open;
lot diatur dari dashboard (0,01-1,00). Posisi dimirror ke akun DEMO
Exness MT5 (bukan uang nyata). Dashboard PWA realtime:
https://vexorhq.github.io/gold-paper-bot/

Siklus: cron 5 menit menjalankan run_all.sh berulang (loop 270 dtk):
kontrol START/STOP+lot via MQTT -> feed Exness -> bot -> mirror demo
-> stream dashboard MQTT + fallback GitHub state branch.

Observasi: tiap entry mencatat snapshot kondisi market (sesi/jam WIB,
ATR, tren M15 (emas), RSI, ADX, jarak EMA20/VWAP dalam ATR, vote 16 indikator,
return/range 5-60m, posisi dalam range 60m, spread, lot) ke
entry_conditions.jsonl (lokal) dan ke posisi/trade (entry_id+market)
untuk analisis penyebab loss per kondisi market. Pencatatan saja,
tidak mengubah strategi.

Pair (19 Des 2026, perintah Junes): XAUUSDm (contract 100) dan
BTCUSDm (contract 1, spread ~6,4, jalan akhir pekan) trading paralel,
state terpisah (state.json / state_btc.json), satu posisi per pair.
Dashboard punya pilihan pair EMAS / BTC / KEDUANYA (default keduanya):
pilihan mengontrol pair yang boleh entry baru via MQTT pair topic;
posisi pair lain tetap dikelola SL/TP. Strategi voting + winrate-75
sama, jarak SL/TP skala ATR5 tiap pair; kunci profit BTC difloor di
atas spread. BELUM backtest BTC — strategi dituning di emas.
Statistik + riwayat dashboard terpisah per pair (Emas XAUUSD / BTC BTCUSD, filter pair di Riwayat, 100 posisi closed terakhir per pair) — tidak dicampur.
