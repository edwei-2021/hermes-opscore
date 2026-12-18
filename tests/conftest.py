import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opscore.transport import TransportDown, TransportTimeout  # noqa: E402


class FakeTransport:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls = []

    def send(self, target, payload):
        self.calls.append((target, payload))
        if self.fail is not None:
            raise self.fail
        return {"platform_msg_id": f"MSG{len(self.calls)}"}


ROUTING_DOC = {
    "version": 1,
    "channels": {
        "home": {"platforms": {
            "telegram": {"to_env": "HOMETG_ID", "whitelist_env": "HOME_WHITELIST"}}},
        "task_demo": {"platforms": {
            "telegram": {"to_env": "TASK_TG_ID", "whitelist_env": "TASK_WHITELIST"},
            "line": {"to_env": "TASK_LINE_ID", "whitelist_env": "TASK_WHITELIST"}}},
        "task_muted": {"platforms": {
            "telegram": {"to_env": "TASK_TG_ID", "whitelist_env": "TASK_WHITELIST"}},
            "mute": True},
        "task_cooldown": {"platforms": {
            "telegram": {"to_env": "TASK_TG_ID", "whitelist_env": "TASK_WHITELIST",
                         "cooldown_s": 999}}},
        "task_ratelimited": {"platforms": {
            "telegram": {"to_env": "TASK_TG_ID", "whitelist_env": "TASK_WHITELIST",
                         "rate_capacity": 1, "rate_window_s": 60, "cooldown_s": 0}}},
    },
}
ENV = {"HOMETG_ID": "tg-home-fake", "TASK_TG_ID": "tg-task-fake",
       "TASK_LINE_ID": "line-task-fake",
       "HOME_WHITELIST": "*", "TASK_WHITELIST": "task_demo, task_other"}


def msg_dict(task_id="task_demo", channel="task_demo", text="hello", **kw):
    d = {"schema_version": 1, "task_id": task_id, "intent": "info",
         "channel": channel, "text": text}
    d.update(kw)
    return d


def build(tmp_path=None, doc=None, env=None):
    from opscore.routing import RoutingConfig
    return RoutingConfig.from_dict(doc if doc is not None else ROUTING_DOC,
                                   env if env is not None else ENV)
