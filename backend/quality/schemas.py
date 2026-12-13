from dataclasses import dataclass
from typing import Optional

@dataclass
class ItemResult:
    item: str
    status: str
    confidence: float
    note: str
    region: Optional[list] = None
    source: str = ""
    measured: Optional[dict] = None
