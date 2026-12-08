"""Factory static tables only. No captured player/cabinet context is distributed."""
import hashlib,json,os
from pathlib import Path

TABLES=Path(os.environ['SDGB_CORE'])/'native-tables.json'

def digest():return hashlib.sha256(TABLES.read_bytes()).hexdigest()

def context():
    tables=json.loads(TABLES.read_text(encoding='utf8'))
    # Supported ordinary paid-play mode constants; not saved cabinet settings.
    return dict(tables,state='STATIC_NATIVE_TABLES',clientId='',machinePlayCount=0,
                isFreePlay=False,isEventMode=False,specialFlags=1024,gameCost=1,
                ticketCost=0,useTicketId=-1)
