"""盘中断板反包各阶段的截止时点与走势窗口。"""

from typing import NamedTuple


class ScanWindow(NamedTuple):
    cutoff: str
    title: str
    trend_label: str
    checkpoints: tuple[str, ...]
    recent_minutes: int = 5

    @property
    def recent_key(self):
        return f'last_{self.recent_minutes}m_pct'


WINDOWS = {
    'tail': ScanWindow('14:50', '14:50 尾盘', '尾盘30分钟',
                       ('09:40', '10:00', '11:30', '14:00', '14:45', '14:50')),
    'open-review-5m': ScanWindow('09:35', '09:35 开盘五分钟复核', '开盘5分钟',
                                 ('09:31', '09:33', '09:35'), recent_minutes=2),
    'open-review': ScanWindow('09:40', '09:40 开盘十分钟复核', '开盘10分钟',
                              ('09:31', '09:35', '09:40')),
}
OPEN_STAGES = WINDOWS.keys() - {'tail'}
