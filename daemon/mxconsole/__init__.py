"""mxconsole — drive the Logitech MX Creative Console on Omarchy.

The package is split so the interesting parts can be tested without hardware:

* :mod:`mxconsole.protocol` — report parsing and LCD packet framing.
* :mod:`mxconsole.profiles` — profile loading and window matching.
* :mod:`mxconsole.actions`  — running a binding.
* :mod:`mxconsole.render`   — drawing the LCD face.
* :mod:`mxconsole.device`   — locating the devices.
* :mod:`mxconsole.daemon`   — the loop that ties it together.
"""

__version__ = "1.0.0"
