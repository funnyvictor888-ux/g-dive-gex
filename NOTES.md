
## 2026-12-13 — Kerem π thread cross-check + reboot (kod degisikligi yok)
- #54 KAPANDI 13 Ara 06:30 UTC TRAIL_STOP -$207. Equity $13,043, DD %5.1. #50-54 toplam -$703 (chop).
- ec_mult DOGRULANDI: risk = size*stop_mesafe*2. EC:1.00 -> $400, EC:0.50 -> $200 (#53, #54). n=2.
- surface_data = snapshots.surface_data jsonb (ayri tablo degil). atm_iv_30d tepe 139.9 @4 Ara 23:50 UTC
  vs Laevitas 140.5; bugun 60.6 vs 60.9 -> pipeline dis kaynakla dogrulandi.
- IV-RV ARTEFAKT: hv_30d 69.3 -> 79.5 (cokus penceresi icinde). Bizim IV-RV +70.6 -> -18.9.
  ~3-4 Ocak 2027'de 4-5 Ara pencereden cikinca IV-RV mekanik olarak pozitife doner. SINYAL DEGIL.
- term_spread_7_30: tepe +72.6 -> bugun +1.9. Panik gostergesi adayi, observe-only.
- hv_30d_real OLU KOLON (hicbir .py yazmiyor).
- BTC 25d skew kaydi yok, eklenmiyor (RR skew options projesinde oldu).
- Reboot 20:20 UTC, cron temiz. PM2 startup kuruldu (pm2-root.service).
  btc-paper / btc-fullstack-shadow STOPPED (KeyboardInterrupt = elle durduruldu), baslatilmadi.
- Takvim: 25 Ara buyuk vade (OI ~%44, baglam). ~3-4 Oca IV-RV pencere donusu.
- Kural: reboot'u ASLA baska komutlarla ayni bloga koyma.
