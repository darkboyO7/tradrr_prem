"""Forex Technical Analysis, Regimes, and Price Structure Engine."""

from __future__ import annotations

from forex.analysis.indicators import ForexTechnicalIndicators
from forex.analysis.patterns import ForexPatternDetector
from forex.analysis.regimes import ForexRegimeDetector

__all__ = [
    "ForexTechnicalIndicators",
    "ForexRegimeDetector",
    "ForexPatternDetector",
]
