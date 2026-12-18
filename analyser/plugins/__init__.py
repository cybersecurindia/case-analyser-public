"""Examiner plugins (EnScript / X-Tensions / PA-script style): parsers, enrichers, reports and actions written in
Python and installed as packages, without changing the product.

Modules
  api       the stable, documented plugin API (``from analyser.plugins import api``) - helper constructors, kinds,
            permissions, API version. The ONLY module plugin code is meant to import from the product.
  manifest  plugin.json validation, API-version compatibility, package hashing (SHA-256), package safety checks
  store     installed packages: <data_dir>/plugins/<id>/ (global) and <case>/plugins/<id>/ (case); audit log
  child     the worker process plugins run in (resource limits, network / file-system guards, RPC client)
  host      the parent side: starts / kills the worker, services its requests, validates every result
  runner    case-level execution: parser plugins over items, enrichers, report sections, actions; writes results

API / UI: analyser/features/plugins.py; SDK documentation: docs/plugins/README.md.

Plugins are CODE. The isolation is best effort (a separate process with time / memory limits, network and
file-system guards, results validated before anything is written); Python cannot be fully sandboxed, so only
install plugins from people you trust.
"""
