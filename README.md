# Gold Scalper — bot XAUUSD demo Exness MT5

Bot scalping agresif demo: data candle/tick langsung dari Exness
XAUUSDm via mt5direct, voting 16 indikator, selalu open posisi saat
START (arah dianalisis dulu). Mode WINRATE-75 (18 Des 2026, perintah
Junes): SL maks 10 poin (5xATR5) + TP 1,5xATR5 + kunci profit +0,2xATR5 setelah gerak 0,3xATR5;
gtime-exit 10 jam — revisi 18 Des malam (live config lama 5W/7L):
backtest 1m no-lookahead PAXG Jun-Nov always-open cost 0,25
winrate 78,7% exp +0,058 poin/trade, kedua paruh positif.
RISIKO EKOR: 1 SL penuh maks ~10 poin, lot 0,05 ~Rp0,9jt,
menghapus banyak kemenangan kecil; belum terbukti live 100 open;
lot diatur dari dashboard (0,01-0,10). Posisi dimirror ke akun DEMO
Exness MT5 (bukan uang nyata). Dashboard PWA realtime:
https://vexorhq.github.io/gold-paper-bot/

Siklus: cron 5 menit menjalankan run_all.sh berulang (loop 270 dtk):
kontrol START/STOP+lot via MQTT -> feed Exness -> bot -> mirror demo
-> stream dashboard MQTT + fallback GitHub state branch.

Observasi: tiap entry mencatat snapshot kondisi market (sesi/jam WIB,
ATR, tren M5, RSI, ADX, jarak EMA20/VWAP dalam ATR, vote 16 indikator,
return/range 5-60m, posisi dalam range 60m, spread, lot) ke
entry_conditions.jsonl (lokal) dan ke posisi/trade (entry_id+market)
untuk analisis penyebab loss per kondisi market. Pencatatan saja,
tidak mengubah strategi.
