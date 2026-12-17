"""analyser.extract — type sniffing, text/metadata extraction, artifacts, entities.

Public interface (see docs/ARCHITECTURE.md):

    from analyser.extract import sniff, analyse, TypeInfo, Analysis, AnalyseOptions
    from analyser.extract.keywords import Matcher
    from analyser.extract.simhash import group_near_duplicates
"""
from .model import Analysis, AnalyseOptions, TypeInfo
from .sniff import sniff
from .analyse import analyse

__all__ = ["sniff", "analyse", "TypeInfo", "Analysis", "AnalyseOptions"]
