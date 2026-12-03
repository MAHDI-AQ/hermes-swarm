"""Pytest root for the plugin package.

Exists so ``python -m pytest tests`` run from this directory collects ``tests/``
instead of treating the plugin root — which has an ``__init__.py`` — as a test
package and importing it as a top-level ``__init__`` module. No fixtures here.
"""
