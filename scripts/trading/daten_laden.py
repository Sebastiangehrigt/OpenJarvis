import sys
from pathlib import Path

from openjarvis.trading.history import *

d = Path(sys.argv[1])
download(
    d, ("XRPUSDT", "DOGEUSDT", "BNBUSDT", "LINKUSDT"), "1H", ms(2022), ms(2026, 12)
)
print("1H fertig", flush=True)
download(d, ("BTCUSDT", "ETHUSDT", "SOLUSDT"), "5m", ms(2022), ms(2026, 12))
print("5m fertig", flush=True)
