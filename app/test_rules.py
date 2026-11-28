from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from src import main


class RulesTests(IsolatedAsyncioTestCase):
    async def test_temperature_threshold(self):
        cache = AsyncMock()
        with patch.object(main, "get_redis", return_value=cache):
            for temperature, expected in [(59, False), (60, False), (61, True)]:
                with self.subTest(temperature=temperature):
                    reading = main.ReadingIn(device_id="sensor-1", temperature=temperature)
                    result = await main.create_reading(reading)
                    self.assertEqual(result["alert_created"], expected)
                    self.assertEqual(result["reading"]["temperature"], temperature)
        self.assertEqual(cache.set.await_count, 4)

    async def test_readiness_when_cache_is_down(self):
        with patch.object(main, "get_redis", side_effect=ConnectionError):
            with self.assertRaises(main.HTTPException) as error:
                await main.ready()
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(await main.live(), {"status": "alive"})
