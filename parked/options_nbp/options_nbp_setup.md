# options_nbp — kurulum (g-dive-gex, observe-only)

## 1. Supabase tablosu (gigkmjutnucssgwcnegn → SQL Editor)

```sql
create table if not exists public.options_nbp (
  hour_utc  timestamptz not null,
  mny       text not null,          -- DOTM/OTM/ATM/ITM/DITM
  mat       text not null,          -- D0/S/M/L
  a_call    double precision,       -- delta-ağırlıklı net taker alım, USD
  a_put     double precision,
  d_dir     double precision,       -- (A_C - A_P)/2  yönsel
  v_vol     double precision,       -- (A_C + A_P)/2  volatilite
  n_trades  int,
  n_block   int,
  rv15      double precision,
  created_at timestamptz default now(),
  primary key (hour_utc, mny, mat)
);
alter table public.options_nbp enable row level security;   -- Senaryo A: anon erişim yok
```

## 2. Wrapper: /root/g-dive-gex/run_options_nbp.sh

```bash
#!/bin/bash
cd /root/g-dive-gex || exit 1
export SUPABASE_URL="https://gigkmjutnucssgwcnegn.supabase.co"
export SUPABASE_KEY="sb_secret_..."        # run_c4_cron.sh'teki ile AYNI service key
python3 options_nbp.py "$@" >> logs/options_nbp.log 2>&1
```

`chmod +x run_options_nbp.sh` → wrapper'ı `.gitignore`'a ekle → `./preflight.sh` GEÇTİ görmeden cron'a koyma
(preflight'ın yeni wrapper'ı tarayıp taramadığını kontrol et, gerekirse listeye ekle).

## 3. Sıra

```bash
pwd                                            # /root/g-dive-gex olduğunu doğrula
python3 options_nbp.py --dry-run               # son saat, ekrana basar
python3 options_nbp.py --dry-run --hours 48    # backfill derinliği test (API ne kadar geri veriyor?)
./run_options_nbp.sh --hours 48                # ilk yazım
crontab -e   →   5 * * * * /root/g-dive-gex/run_options_nbp.sh
```

Sanity kontrolleri (dry-run çıktısında):
- Saatlik `trades` birkaç yüz–birkaç bin aralığında olmalı. 0 ise endpoint/parametre hatası var.
- `skip` oranı yaklaşık %20'yi geçmemeli (|Δ| 0.02–0.98 dışı + D0 vadesi).
- RV15 0.25–0.90 aralığında olmalı.
- **Too-good kontrolü:** OTM D_dir saatlik spot getirisiyle eşzamanlı olarak çok yüksek korele çıkarsa (|r|>0.5), bu sinyal değil, gex_z'deki gibi fiyatın gölgesidir.

## 4. Pre-registered test (verinin birikmesi bekleniyor, ~6–8 hafta)

H1: OTM+DOTM, S+M vade toplam D_dir'in **günlük** z-skoru, ertesi 1–3 günlük BTC getirisini öngörür.
Kabul: Spearman p<0.10 **VE** C4 ghost/trade girişlerinde D_dir yönü trade yönüyle uyumluysa TP oranı > baseline×1.5.
Red: bunlardan biri sağlanmazsa → ELİMİNE, "Elenen sinyaller" listesine.
Not: paper'ın kendi sonucu bu hipotez için NEGATİF (spot getiri öngörüsü yok). Önsel düşük.

H2 (paper'ın asıl bulgusu, gdive-options için): V_vol → ΔIV. Bu C4'ün değil, options chat'inin işi.

```sql
-- günlük toplu yönsel baskı
select date_trunc('day', hour_utc) d,
       sum(d_dir) filter (where mny in ('OTM','DOTM') and mat in ('S','M')) as d_otm,
       sum(v_vol) filter (where mny in ('OTM','DOTM') and mat in ('S','M')) as v_otm,
       sum(n_trades) n
from options_nbp group by 1 order by 1;
```
