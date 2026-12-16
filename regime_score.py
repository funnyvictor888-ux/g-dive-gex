"""A-track kompozit rejim skoru — gunluk CHOP-14 + ADX-14 (saf fiyat, Deribit).
score = (1 - chop_rank) + adx_rank ; esik analizde uygulanir (yaziya gomulmez).
open_ghost icinden cagrilir; hata olursa None doner, ghost acilisini KIRMAZ."""
import time
import numpy as np, pandas as pd, requests

_D = "https://www.deribit.com/api/v2/public/get_tradingview_chart_data"

def _wilder(s, n): return s.ewm(alpha=1/n, adjust=False).mean()

def compute_regime_score():
    try:
        e = int(time.time()*1000); s = e - 800*86400*1000
        d = requests.get(_D, params={"instrument_name":"BTC-PERPETUAL","resolution":"1D",
            "start_timestamp":s,"end_timestamp":e}, timeout=15).json()["result"]
        if not d.get("ticks"): return {"regime_score": None, "regime_di_up": None}
        df = pd.DataFrame({"h":d["high"],"l":d["low"],"c":d["close"]})
        h,l,c = df["h"],df["l"],df["c"]; pc=c.shift(1)
        tr = pd.concat([h-l,(h-pc).abs(),(l-pc).abs()],axis=1).max(axis=1)
        chop = 100*np.log10(tr.rolling(14).sum()/(h.rolling(14).max()-l.rolling(14).min()))/np.log10(14)
        up=h.diff(); dn=-l.diff()
        pdm=np.where((up>dn)&(up>0),up,0.0); mdm=np.where((dn>up)&(dn>0),dn,0.0)
        atr=_wilder(tr,14)
        pdi=100*_wilder(pd.Series(pdm,index=df.index),14)/atr
        mdi=100*_wilder(pd.Series(mdm,index=df.index),14)/atr
        dx=100*(pdi-mdi).abs()/(pdi+mdi).replace(0,np.nan)
        adx=_wilder(dx,14)
        m=pd.DataFrame({"chop":chop,"adx":adx,"pdi":pdi,"mdi":mdi}).dropna()
        if len(m)<50: return {"regime_score": None, "regime_di_up": None}
        i=len(m)-1; lo=max(0,i-250)
        cr=(m["chop"].iloc[lo:i] < m["chop"].iloc[i]).mean()
        ar=(m["adx"].iloc[lo:i]  < m["adx"].iloc[i]).mean()
        score=(1-cr)+ar
        return {"regime_score": round(float(score),4),
                "regime_di_up": bool(m["pdi"].iloc[i] > m["mdi"].iloc[i])}
    except Exception as ex:
        print(f"[regime_score] hata (yutuldu): {ex}")
        return {"regime_score": None, "regime_di_up": None}

if __name__ == "__main__":
    print(compute_regime_score())
