"""Client for the bdsp.io website API (v2): what you can read, its files, and where its data are.

Standard library only. The `bdsp` command (bdsp.web.cli) wraps it. See docs/bdsp-io-client.md.
"""
from bdsp.web.client import ApiError, Client

__all__ = ['ApiError', 'Client']
