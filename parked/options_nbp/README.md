# options_nbp — PARKED (13 Ara 2026), DEPLOY EDİLMEDİ

Deribit BTC opsiyon Net Buying Pressure toplayıcı (Alexander-Deng-Feng-Wan 2023, JFinM; arXiv 2109.02776).

Neden park edildi:
- C4: Paper'ın kendi testinde order imbalance saatlik/günlük/5g spot getiriyi ÖNGÖRMÜYOR. Bulgu akış→ΔIV (eşzamanlı).
- SPX: CBOE delayed_quotes imzasız (taker yönü yok), imzalı veri ücretli.
- Öncelik: mevcut taker_flow / oi_data / surface_data birikimini test etmek.

Ne zaman açılır: gdive-options IV tahmini için (H2) ya da IBKR paper aşamasında imzalı akış gelirse.
Kurulum adımları: options_nbp_setup.md. Birim testi: python3 test_nbp.py (geçti, sentetik veri).
Canlı Deribit ile HİÇ test edilmedi.
