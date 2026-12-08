import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desktop.service_controller import DesktopServiceController

c = DesktopServiceController()

basket = [
    'NSE:TCS', 'NSE:RELIANCE', 'NSE:INFY', 'NSE:HDFCBANK',
    'NSE:ICICIBANK', 'NSE:SBIN', 'NSE:BHARTIARTL', 'NSE:ITC',
    'BSE:500325', 'BSE:532540', 'BSE:500209'
]

buy_candidates = []
sell_candidates = []
neutral_candidates = []
no_trade_candidates = []

for sym in basket:
    res = c.evaluate_instrument(sym)
    sig = res.get('signal', 'NO-TRADE')
    item = {
        'symbol': res.get('canonical_symbol', sym),
        'market': res.get('market'),
        'price': res.get('last_price'),
        'confidence': res.get('confidence_pct'),
        'horizon': res.get('horizon_label'),
        'data_timestamp': res.get('data_timestamp'),
        'entry': res.get('entry_price'),
        'stop': res.get('stop_loss'),
        'target': res.get('take_profit'),
        'rr': res.get('risk_reward_ratio'),
        'freshness': res.get('data_provenance', {}).get('freshness_label'),
        'why': res.get('why_bullets', [])[:2],
        'rejections': res.get('rejection_reasons', []),
    }
    if sig == 'BUY':
        buy_candidates.append(item)
    elif sig == 'SELL':
        sell_candidates.append(item)
    elif sig == 'NEUTRAL':
        neutral_candidates.append(item)
    else:
        no_trade_candidates.append(item)

# Sort candidates by confidence descending
buy_candidates.sort(key=lambda x: x['confidence'], reverse=True)
sell_candidates.sort(key=lambda x: x['confidence'], reverse=True)
no_trade_candidates.sort(key=lambda x: x['confidence'], reverse=True)

print(f"=== VALID BUY CANDIDATES ({len(buy_candidates)}) ===")
for x in buy_candidates:
    print(f"  {x['symbol']:<14} | Price: {x['price']:<9.2f} | Conf: {x['confidence']}% | Entry: {x['entry']:<9.2f} | Stop: {x['stop']:<9.2f} | Target: {x['target']:<9.2f} | RR: {x['rr']} | Status: {x['freshness']} | TS: {x['data_timestamp']}")

print(f"\n=== VALID SELL CANDIDATES ({len(sell_candidates)}) ===")
for x in sell_candidates:
    print(f"  {x['symbol']:<14} | Price: {x['price']:<9.2f} | Conf: {x['confidence']}% | Entry: {x['entry']:<9.2f} | Stop: {x['stop']:<9.2f} | Target: {x['target']:<9.2f} | RR: {x['rr']} | Status: {x['freshness']} | TS: {x['data_timestamp']}")

print(f"\n=== NEUTRAL / BALANCED OBSERVATIONS ({len(neutral_candidates)}) ===")
for x in neutral_candidates:
    print(f"  {x['symbol']:<14} | Price: {x['price']:<9.2f} | Conf: {x['confidence']}%")

print(f"\n=== NO_TRADE / ABSTENTION OBSERVATIONS ({len(no_trade_candidates)}) ===")
for x in no_trade_candidates:
    rej = x['rejections'][0] if x['rejections'] else (x['why'][0] if x['why'] else 'No reasons')
    print(f"  {x['symbol']:<14} | Conf: {x['confidence']}% | Price: {x['price']:<9.2f} | Status: {x['freshness']} | Rejection: {rej}")
