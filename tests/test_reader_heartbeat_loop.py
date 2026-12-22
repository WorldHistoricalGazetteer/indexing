"""place#341: an idle gateway worker must still announce its geom reader."""

import asyncio
import unittest
from unittest import mock

from gateway import spatial


class IdleWorkerTicks(unittest.TestCase):

    def test_loop_ticks_without_any_request(self):
        reader = mock.Mock()

        async def run():
            task = asyncio.create_task(spatial.keep_reader_announced())
            while reader.tick.call_count < 2:
                await asyncio.sleep(0.01)
            task.cancel()

        with mock.patch.object(spatial, "get_geom_reader", return_value=reader), \
                mock.patch.object(spatial, "HEARTBEAT_TICK_S", 0.01):
            asyncio.run(asyncio.wait_for(run(), 5))


if __name__ == "__main__":
    unittest.main()
