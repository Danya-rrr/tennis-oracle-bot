"""python3 -m itfbot <команда>: те саме, що python3 itf_bot.py <команда>."""
import runpy

runpy.run_module("itfbot.cli", run_name="__main__")
