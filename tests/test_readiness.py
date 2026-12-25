from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from wait_ready import wait_ready


def test_reset_then_unavailable_then_ready():
    probes = [CompletedProcess([], 56, '000', 'reset'), CompletedProcess([], 0, '503', ''),
              CompletedProcess([], 0, '200', '')]
    with patch('wait_ready.subprocess.check_output', return_value='running exit=0') as state, \
         patch('wait_ready.subprocess.run', side_effect=probes), patch('wait_ready.time.sleep'):
        wait_ready('backend', 'http://localhost')
        assert state.call_count == 3


def test_crash_during_startup():
    with patch('wait_ready.subprocess.check_output', side_effect=['running exit=0', 'exited exit=86']), \
         patch('wait_ready.subprocess.run', return_value=CompletedProcess([], 56, '000', 'reset')) as probe, \
         patch('wait_ready.time.sleep'):
        with pytest.raises(RuntimeError, match='exited exit=86.*curl=56'):
            wait_ready('backend', 'http://localhost')
        probe.assert_called_once()


def test_deadline():
    with patch('wait_ready.time.monotonic', side_effect=[0, 0, 0, 0, 1, 1]), \
         patch('wait_ready.subprocess.check_output', return_value='running exit=0'), \
         patch('wait_ready.subprocess.run', return_value=CompletedProcess([], 0, '503', '')), \
         patch('wait_ready.time.sleep'):
        with pytest.raises(TimeoutError, match='HTTP=503'):
            wait_ready('backend', 'http://localhost', timeout=1)
