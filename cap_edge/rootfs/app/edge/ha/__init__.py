"""Home Assistant REST bridge (Edge-local). No MQTT."""

from edge.ha.config import HaConfig, load_ha_config, save_ha_config
from edge.ha.notify import HaNotifier

__all__ = [
    "HaConfig",
    "HaNotifier",
    "load_ha_config",
    "save_ha_config",
]
