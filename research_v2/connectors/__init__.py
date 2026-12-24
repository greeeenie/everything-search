"""Native marketplace connector contracts and shared transport."""

from .asna import AsnaConnector
from .autopiter import AutopiterConnector
from .avtoall import AvtoallConnector
from .base import (
    ConnectorCardResult,
    ConnectorSearchResult,
    ConnectorTransport,
    MarketplaceConnector,
    SourceOutcome,
)
from .baucenter import BaucenterConnector
from .bi_bi import BiBiConnector
from .bookvoed import BookvoedConnector
from .chitai_gorod import ChitaiGorodConnector
from .eapteka import EaptekaConnector
from .emex import EmexConnector
from .labirint import LabirintConnector
from .litres import LitresConnector
from .maxidom import MaxidomConnector
from .registry import NativeMarketplaceHub
from .stroylandiya import StroylandiyaConnector
from .uteka import UtekaConnector
from .vseinstrumenti import VseInstrumentiConnector
from .zdravcity import ZdravcityConnector

__all__ = [
    "AutopiterConnector",
    "AvtoallConnector",
    "EmexConnector",
    "BiBiConnector",
    "UtekaConnector",
    "ZdravcityConnector",
    "EaptekaConnector",
    "AsnaConnector",
    "BaucenterConnector",
    "VseInstrumentiConnector",
    "MaxidomConnector",
    "StroylandiyaConnector",
    "ChitaiGorodConnector",
    "BookvoedConnector",
    "LabirintConnector",
    "LitresConnector",
    "ConnectorCardResult",
    "ConnectorSearchResult",
    "ConnectorTransport",
    "MarketplaceConnector",
    "NativeMarketplaceHub",
    "SourceOutcome",
]
