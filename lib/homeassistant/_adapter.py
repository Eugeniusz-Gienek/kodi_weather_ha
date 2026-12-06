import time
import urllib.parse
from typing import Callable, Dict, Union

import requests, urllib3
from requests import RequestException

from ._errors import RequestError, RequestErrorCode
from ._forecast import (
    HomeAssistantForecast, HomeAssistantCurrentForecast, HomeAssistantHourlyForecast, HomeAssistantDailyForecast
)
from ._sun import HomeAssistantSunInfo, HomeAssistantSunState

# If the user selects not to check for SSL certificate, this doesn't mean we have to flood the log with the mentions of that being bad. User has a choice.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

class HomeAssistantAdapter:
    TIMEOUT = (5, 15)   # seconds: connect, read

    @staticmethod
    def __make_headers_from_token(token: str) -> Dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # Only these can get better on their own. A 401 or 404 won't, and every retried 401 is one more
    # "invalid authentication" warning in HA's log (or a step closer to an IP ban if that's enabled).
    _RETRYABLE_STATUS = (408, 429, 500, 502, 503, 504)

    @staticmethod
    def _default_wait(seconds: float) -> bool:
        """Sleeps; returns True if we should give up (the Kodi side passes an abort-aware version)."""
        time.sleep(seconds)
        return False

    @staticmethod
    def __api_url(server_url: str, path: str) -> str:
        # Home Assistant can't live under a sub path, so only scheme://host:port of the setting counts.
        parts = urllib.parse.urlsplit(server_url)
        return "%s://%s%s" % (parts.scheme, parts.netloc, path)

    @staticmethod
    def __request(url: str, token: str, post: bool = False,
                  data: Union[Dict[str, str], None] = None, check_ssl = True, request_attempts = 5,
                  wait: Callable[[float], bool] = None) -> requests.Response:
        method = "POST" if post else "GET"
        wait = wait or HomeAssistantAdapter._default_wait
        try:
            request_attempts = max(1, int(request_attempts))
        except (TypeError, ValueError):
            request_attempts = 5
        headers = HomeAssistantAdapter.__make_headers_from_token(token=token)
        err_code_received = RequestErrorCode.UNREACHABLE
        err_msg = "No response"
        for attempt in range(request_attempts):
            # 1, 2, 4, 8, 8... seconds between attempts - gives the network time to come up after boot
            if attempt and wait(min(2 ** (attempt - 1), 8)):
                break
            try:
                # verify= is simply ignored by requests for plain http, so one code path is enough
                if post:
                    r = requests.post(url=url, headers=headers, json=data, params={"return_response": True},
                                      verify=check_ssl, timeout=HomeAssistantAdapter.TIMEOUT)
                else:
                    r = requests.get(url=url, headers=headers, params=data, verify=check_ssl,
                                     timeout=HomeAssistantAdapter.TIMEOUT)
            except requests.exceptions.SSLError as e:
                err_code_received, err_msg = RequestErrorCode.SSL, str(e)
                break   # a certificate won't fix itself in a few seconds
            except (requests.exceptions.MissingSchema, requests.exceptions.InvalidSchema,
                    requests.exceptions.InvalidURL, ValueError) as e:
                err_code_received, err_msg = RequestErrorCode.BAD_URL, str(e)
                break
            except RequestException as e:
                err_code_received, err_msg = RequestErrorCode.UNREACHABLE, str(e)
                continue
            if r.ok:
                return r
            err_code_received, err_msg = r.status_code, r.text
            if r.status_code not in HomeAssistantAdapter._RETRYABLE_STATUS:
                break
        raise RequestError(error_code=err_code_received, url=url, method=method, body=err_msg)

    @staticmethod
    def __json(response: requests.Response) -> dict:
        """Home Assistant always answers its API with a JSON object; anything else means we're
        talking to something else (wrong port, a reverse proxy's login page, a router page...)."""
        try:
            data = response.json()
        except ValueError:
            raise RequestError(error_code=RequestErrorCode.NOT_HOME_ASSISTANT, url=response.url,
                               method=response.request.method if response.request else "GET",
                               body=response.text[:500])
        if not isinstance(data, dict):
            raise RequestError(error_code=RequestErrorCode.NOT_HOME_ASSISTANT, url=response.url,
                               method=response.request.method if response.request else "GET",
                               body=response.text[:500])
        return data

    @staticmethod
    def filter_attributes(attributes_received,forecast_type='current'):
        output_attributes = {}
        allowed_keys = [
            'temperature',
            'dew_point',
            'temperature_unit',
            'humidity',
            'uv_index',
            'pressure',
            'pressure_unit',
            'wind_bearing',
            'wind_speed',
            'wind_speed_unit',
            'precipitation_unit',
            'supported_features',
            'visibility_unit',
            'attribution',
            'friendly_name',
            'cloud_coverage'
        ]
        if forecast_type == 'hourly':
            allowed_keys = [
                'temperature',
                'humidity',
                'uv_index',
                'wind_bearing',
                'wind_speed',
                'cloud_coverage',
                'condition',
                'datetime',
                'precipitation',
            ]
        elif forecast_type == 'daily':
            allowed_keys = [
                'temperature',
                'humidity',
                'uv_index',
                'wind_bearing',
                'wind_speed',
                'condition',
                'datetime',
                'precipitation',
                'templow',
            ]
        for key in attributes_received:
            if key in allowed_keys:
                output_attributes[key] = attributes_received[key]
        for key in allowed_keys:
            if not key in output_attributes:
                output_attributes[key] = None
        return output_attributes

    @staticmethod
    def get_forecast(server_url: str, entity_id: str, token: str, check_ssl: bool, request_attempts: int,
                     wait: Callable[[float], bool] = None) -> HomeAssistantForecast:
        # Based on Home Assistant's WeatherEntityFeature IntFlag
        FORECAST_DAILY = 1
        FORECAST_HOURLY = 2

        current_url = HomeAssistantAdapter.__api_url(server_url, f"/api/states/{entity_id}")
        forecast_url = HomeAssistantAdapter.__api_url(server_url, "/api/services/weather/get_forecasts")

        current = HomeAssistantAdapter.__request(url=current_url, token=token, check_ssl=check_ssl, request_attempts=request_attempts, wait=wait)
        current_json = HomeAssistantAdapter.__json(current)
        current_forecast_attributes = HomeAssistantAdapter.filter_attributes(current_json["attributes"], 'current')
        current_forecast_attributes['condition'] = current_json['state']
        supported_features = current_json.get("attributes", {}).get("supported_features", 0)
        if supported_features is None:
            supported_features = 0

        hourly_forecast_attributes = []
        if supported_features & FORECAST_HOURLY:
            try:
                hourly = HomeAssistantAdapter.__request(
                    url=forecast_url, token=token, post=True, data={"entity_id": entity_id, "type": "hourly"}, check_ssl=check_ssl, request_attempts=request_attempts, wait=wait
                )
                hourly_forecast_attributes = [HomeAssistantAdapter.filter_attributes(hourly_forecast, 'hourly') for hourly_forecast in HomeAssistantAdapter.__json(hourly)["service_response"][entity_id]["forecast"]]
            except RequestError:
                hourly_forecast_attributes = []

        daily_forecast_attributes = []
        if supported_features & FORECAST_DAILY:
            try:
                daily = HomeAssistantAdapter.__request(
                    url=forecast_url, token=token, post=True, data={"entity_id": entity_id, "type": "daily"}, check_ssl=check_ssl, request_attempts=request_attempts, wait=wait
                )
                daily_forecast_attributes = [HomeAssistantAdapter.filter_attributes(daily_forecast, 'daily') for daily_forecast in HomeAssistantAdapter.__json(daily)["service_response"][entity_id]["forecast"]]
            except RequestError:
                daily_forecast_attributes = []

        return HomeAssistantForecast(
            current=HomeAssistantCurrentForecast(**current_forecast_attributes),
            hourly=[
                HomeAssistantHourlyForecast(**hourly_forecast)
                for hourly_forecast in hourly_forecast_attributes
            ],
            daily=[
                HomeAssistantDailyForecast(**daily_forecast)
                for daily_forecast in daily_forecast_attributes
            ],
        )

    @staticmethod
    def get_sun_info(server_url: str, entity_id: str, token: str, check_ssl: bool, request_attempts: int,
                     wait: Callable[[float], bool] = None) -> HomeAssistantSunInfo:
        sun_url = HomeAssistantAdapter.__api_url(server_url, f"/api/states/{entity_id}")
        sun = HomeAssistantAdapter.__request(url=sun_url, token=token, check_ssl=check_ssl, request_attempts=request_attempts, wait=wait)
        sun_data = HomeAssistantAdapter.__json(sun)
        return HomeAssistantSunInfo(**sun_data["attributes"], state=HomeAssistantSunState(sun_data["state"]))
