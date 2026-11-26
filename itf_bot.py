#!/usr/bin/env python3
"""Точка входу для cron і DEPLOY/DAILY: python3 itf_bot.py <команда>. Уся логіка в пакеті itfbot/."""
import runpy

runpy.run_module("itfbot.cli", run_name="__main__")
