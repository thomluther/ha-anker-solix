"""Anker Power/Solix Cloud API class energy related methods."""
# ruff: noqa: N806

from __future__ import annotations  # noqa: TID251

from datetime import datetime, time, timedelta
from pathlib import Path
from statistics import mean
from typing import TYPE_CHECKING

from .apitypes import (
    API_ENDPOINTS,
    API_FILEPREFIXES,
    SolarbankUsageMode,
    SolixDeviceType,
)
from .errors import AnkerSolixError
from .helpers import convertToKwh

if TYPE_CHECKING:
    from .api import AnkerSolixApi


async def energy_daily(  # noqa: C901
    self: AnkerSolixApi,
    siteId: str,
    deviceSn: str,
    startDay: datetime | None = None,
    numDays: int = 1,
    dayTotals: bool = False,
    devTypes: set | None = None,
    fromFile: bool = False,
    showProgress: bool = False,
) -> dict:
    """Fetch daily Energy data for given interval and provide it in a table format dictionary.

    Solar production data is always queried if devtypes does not contain 'solarbank_pps'.
    Additional energy data will be queried for devtypes 'solarbank', 'smartmeter' or 'ev_charger'.
    The number of queries is optimized if dayTotals is True
    Example:
    {"2023-09-29": {"date": "2023-09-29", "solar_production": "1.21", "battery_discharge": "0.47", "battery_charge": "0.56"},
     "2023-09-30": {"date": "2023-09-30", "solar_production": "3.07", "battery_discharge": "1.06", "battery_charge": "1.39"}}
    """
    table = {}
    today = datetime.combine(datetime.now(), datetime.min.time()).astimezone()
    if not devTypes or not isinstance(devTypes, set):
        devTypes = set()
    if not isinstance(startDay, datetime):
        startDay = today
    startDay = startDay.astimezone()
    future = today + timedelta(days=7)
    # check daily range and limit to 1 year max and avoid future days in more than 1 week
    if startDay > future:
        startDay = future
        numDays = 1
    elif (startDay + timedelta(days=numDays)) > future:
        numDays = (future - startDay).days + 1
    numDays = min(366, max(1, numDays))
    other_pv = bool(
        ((self.sites.get(siteId) or {}).get("feature_switch") or {}).get(
            "show_third_party_pv_panel"
        )
    )
    # get single solarbank device to check various energy types supported for query
    sb2s = [
        item
        for item in (self.devices.values())
        if item.get("site_id") == siteId
        and item.get("type") == SolixDeviceType.SOLARBANK.value
        and item.get("generation", 0) >= 2
    ]
    if not deviceSn and len(sb2s) == 1:
        # assign single SB gen 2 or later to verify which PV channels to query
        sb2 = sb2s[0]
    else:
        sb2 = {}

    # first get solarbank export
    if SolixDeviceType.SOLARBANK.value in devTypes:
        # get first data period from file or api
        justify_daytotals = bool(dayTotals and sb2s)
        if fromFile:
            resp = (
                await self.apisession.loadFromFile(
                    Path(self.testDir())
                    / f"{API_FILEPREFIXES['energy_solarbank']}_{siteId}.json"
                )
            ).get("data", {})
        else:
            resp = await self.energy_analysis(
                siteId=siteId,
                deviceSn=deviceSn,
                rangeType="week",
                startDay=startDay,
                endDay=startDay
                if justify_daytotals
                else startDay + timedelta(days=numDays - 1),
                devType="solarbank",
            )
        items = resp.get("power") or []
        # power unit is incorrectly wh, but values are kWh
        # unit = resp.get("power_unit") or ""
        unit = "kwh"
        t_unit = resp.get("total_energy_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        "battery_discharge": convertToKwh(
                            val=item.get("value") or None, unit=unit
                        ),
                    }
                )
                table.update({daystr: entry})
        # Solarbank 2 has AC socket output and battery to home related totals for given interval. If requested, make daily queries for given interval
        if justify_daytotals and table:
            for day in [
                startDay + timedelta(days=x)
                for x in range(min(len(items), numDays) if fromFile else numDays)
            ]:
                daystr = day.strftime("%Y-%m-%d")
                entry = table.get(daystr, {"date": daystr})
                # update response only for real requests if not first day which was already queried
                if not fromFile and day != startDay:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=day,
                        endDay=day,
                        devType="solarbank",
                    )
                    # get first item from breakdown list for single day queries
                    item = next(iter(resp.get("power") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                "battery_discharge": convertToKwh(
                                    val=item.get("value") or None, unit=unit
                                ),
                            }
                        )
                entry.update(
                    {
                        "date": daystr,
                        "ac_socket": convertToKwh(
                            val=resp.get("ac_out_put_total") or None, unit=t_unit
                        ),
                        "battery_to_home": convertToKwh(
                            val=resp.get("battery_to_home_total") or None, unit=t_unit
                        ),
                        "grid_to_battery": convertToKwh(
                            val=resp.get("grid_to_battery_total") or None, unit=t_unit
                        ),
                        "3rd_party_pv_to_bat": convertToKwh(
                            val=resp.get("third_party_pv_to_bat") or None, unit=t_unit
                        )
                        if other_pv
                        else None,
                    }
                )
                table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s solarbank energy for %s",
                        self.apisession.nickname,
                        daystr,
                    )
        if showProgress:
            self._logger.info(
                "Received api %s solarbank energy for period",
                self.apisession.nickname,
            )

    # Get home usage energy types if device is solarbank generation 2, smart meter, smart plugs, solarbank_pps
    if (SolixDeviceType.SOLARBANK.value in devTypes and sb2s) or (
        {
            SolixDeviceType.SMARTMETER.value,
            SolixDeviceType.SMARTPLUG.value,
            SolixDeviceType.SOLARBANK_PPS.value,
        }
        & devTypes
    ):
        # get first data period from file or api
        justify_daytotals = bool(dayTotals)
        if fromFile:
            # first try file with device SN
            if not (
                resp := (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_home_usage']}_{deviceSn}_{siteId}.json"
                    )
                ).get("data", {})
            ):
                resp = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_home_usage']}_{siteId}.json"
                    )
                ).get("data", {})
        else:
            resp = await self.energy_analysis(
                siteId=siteId,
                deviceSn=deviceSn,
                rangeType="week",
                startDay=startDay,
                endDay=startDay
                if justify_daytotals
                else startDay + timedelta(days=numDays - 1),
                devType="home_usage",
            )
        items = resp.get("power") or []
        # power unit is incorrectly wh, but values are kWh
        # unit = resp.get("power_unit") or ""
        unit = "kwh"
        t_unit = resp.get("total_energy_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        "home_usage": convertToKwh(
                            val=item.get("value") or None, unit=unit
                        ),
                    }
                )
                table.update({daystr: entry})
        # Home usage has Grid import and smart plug related totals for given interval. If requested, make daily queries for given interval
        if justify_daytotals and table:
            for day in [
                startDay + timedelta(days=x)
                for x in range(min(len(items), numDays) if fromFile else numDays)
            ]:
                daystr = day.strftime("%Y-%m-%d")
                entry = table.get(daystr, {"date": daystr})
                # update response only for real requests if not first day which was already queried
                if not fromFile and day != startDay:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=day,
                        endDay=day,
                        devType="home_usage",
                    )
                    # get first item from breakdown list for single day queries
                    item = next(iter(resp.get("power") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                "home_usage": convertToKwh(
                                    val=item.get("value") or None, unit=unit
                                ),
                            }
                        )
                entry.update(
                    {
                        "date": daystr,
                        "grid_to_home": convertToKwh(
                            val=resp.get("grid_to_home_total") or None, unit=t_unit
                        ),
                        "smartplugs_total": convertToKwh(
                            val=(resp.get("smart_plug_info") or {}).get("total_power")
                            or None,
                            unit=t_unit,
                        ),
                        # reuse value from solarbank query if not provided in response
                        "battery_to_home": convertToKwh(
                            val=resp.get("battery_to_home_total"), unit=t_unit
                        )
                        or entry.get("battery_to_home")
                        or None,
                    }
                )
                # Add Smart Plug details if available
                if (
                    plug_list := (resp.get("smart_plug_info") or {}).get(
                        "smartplug_list"
                    )
                    or []
                ):
                    entry.update(
                        {
                            "smartplug_list": [
                                {
                                    "device_sn": plug.get("device_sn"),
                                    "alias": plug.get("device_name"),
                                    "energy": convertToKwh(
                                        val=plug.get("total_power"), unit=unit
                                    ),
                                }
                                for plug in plug_list
                            ]
                        }
                    )
                table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s home_usage energy for %s",
                        self.apisession.nickname,
                        daystr,
                    )
        if showProgress:
            self._logger.info(
                "Received api %s home_usage energy for period",
                self.apisession.nickname,
            )

    # Add grid stats from smart reader only if solarbank not requested, otherwise grid data available in solarbank and solar responses
    # 3rd party export to grid only available in grid stats, query only required if 3rd party PV supported by site
    if SolixDeviceType.SMARTMETER.value in devTypes and (
        SolixDeviceType.SOLARBANK.value not in devTypes or other_pv
    ):
        if fromFile:
            resp = (
                await self.apisession.loadFromFile(
                    Path(self.testDir())
                    / f"{API_FILEPREFIXES['energy_grid']}_{siteId}.json"
                )
            ).get("data", {})
        else:
            resp = await self.energy_analysis(
                siteId=siteId,
                deviceSn=deviceSn,
                rangeType="week",
                startDay=startDay,
                endDay=startDay + timedelta(days=numDays - 1),
                devType="grid",
            )
        items = resp.get("power") or []
        # power unit is incorrectly wh, but values are kWh
        # unit = resp.get("power_unit") or ""
        unit = "kwh"
        t_unit = resp.get("total_energy_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        # grid export is negative, convert to re-use as solar_to_grid value
                        "solar_to_grid": convertToKwh(
                            val=item.get("value", "").replace("-", "", 1) or None,
                            unit=unit,
                        ),
                    }
                )
                table.update({daystr: entry})
        items = resp.get("charge_trend") or []
        c_unit = resp.get("charge_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        "grid_to_home": convertToKwh(
                            val=item.get("value") or None, unit=c_unit
                        ),
                    }
                )
                table.update({daystr: entry})
        # Only Grid has 3rd party to grid value for given interval. If requested, make daily queries for given interval
        if justify_daytotals and table:
            for day in [
                startDay + timedelta(days=x)
                for x in range(min(len(items), numDays) if fromFile else numDays)
            ]:
                daystr = day.strftime("%Y-%m-%d")
                entry = table.get(daystr, {"date": daystr})
                # update response only for real requests if not first day which was already queried
                if not fromFile and day != startDay:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=day,
                        endDay=day,
                        devType="grid",
                    )
                    # get first item from breakdown list for single day queries
                    item = next(iter(resp.get("power") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                # grid export is negative, convert to re-use as solar_to_grid value
                                "solar_to_grid": convertToKwh(
                                    val=item.get("value", "").replace("-", "", 1)
                                    or None,
                                    unit=unit,
                                ),
                            }
                        )
                    item = next(iter(resp.get("charge_trend") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                "grid_to_home": convertToKwh(
                                    val=item.get("value") or None, unit=c_unit
                                ),
                            }
                        )
                entry.update(
                    {
                        "date": daystr,
                        "3rd_party_pv_to_grid": convertToKwh(
                            val=resp.get("third_party_pv_to_grid") or None, unit=t_unit
                        )
                        if other_pv
                        else None,
                    }
                )
                table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s grid energy for %s",
                        self.apisession.nickname,
                        daystr,
                    )
        if showProgress:
            self._logger.info(
                "Received api %s grid energy for period",
                self.apisession.nickname,
            )

    # Add solar energy per channel if supported by device, e.g. Solarbank 2 embedded inverter
    if SolixDeviceType.INVERTER.value in devTypes:
        for ch in ["pv" + str(num) for num in range(1, 5)] + ["micro_inverter"]:
            # query only if provided device SN has solar power values in cache
            if f"solar_power_{ch.replace('pv', '')}" in sb2 or f"{ch}_power" in sb2:
                if fromFile:
                    resp = (
                        await self.apisession.loadFromFile(
                            Path(self.testDir())
                            / f"{API_FILEPREFIXES['energy_solar_production']}_{ch.replace('_', '')}_{siteId}.json"
                        )
                    ).get("data") or {}
                else:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=startDay,
                        endDay=startDay + timedelta(days=numDays - 1),
                        devType=f"solar_production_{ch.replace('_', '')}",
                    )
                items = resp.get("power") or []
                # power unit is incorrectly wh, but values are kWh
                # unit = resp.get("power_unit") or ""
                unit = "kwh"
                t_unit = resp.get("total_energy_unit") or ""
                # for file usage ensure that last item is used if today is included
                start = (
                    len(items) - 1
                    if fromFile
                    and datetime.now().astimezone().date() == startDay.date()
                    else 0
                )
                for idx, item in enumerate(items[start : start + numDays]):
                    if fromFile:
                        daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
                    else:
                        daystr = item.get("time")
                    if daystr:
                        entry = table.get(daystr, {"date": daystr})
                        entry.update(
                            {
                                "date": daystr,
                                f"solar_production_{ch.replace('_', '')}": convertToKwh(
                                    val=item.get("value") or None, unit=unit
                                ),
                            }
                        )
                        table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s solar_production_%s energy for period",
                        self.apisession.nickname,
                        ch.replace("_", ""),
                    )

    # Add ev_charger stats for used energies
    if SolixDeviceType.EV_CHARGER.value in devTypes:
        # This has no useful daily totals, breakdown is in interval values
        justify_daytotals = False
        if fromFile:
            # first try file with device SN
            if not (
                resp := (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_ev_charger']}_{deviceSn}_{siteId}.json"
                    )
                ).get("data", {})
            ):
                resp = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_ev_charger']}_{siteId}.json"
                    )
                ).get("data", {})
        else:
            resp = await self.energy_analysis(
                siteId=siteId,
                deviceSn=deviceSn,
                rangeType="week",
                startDay=startDay,
                endDay=startDay + timedelta(days=numDays - 1),
                devType="ev_charger",
            )
        items = resp.get("power") or []
        # power unit is incorrectly wh, but values are kWh
        # unit = resp.get("power_unit") or ""
        unit = "kwh"
        t_unit = resp.get("total_energy_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        "ev_charge": convertToKwh(
                            val=item.get("value") or None, unit=unit
                        ),
                    }
                )
                table.update({daystr: entry})
        # No additional useful data available in totals for now
        if justify_daytotals and table:
            for day in [
                startDay + timedelta(days=x)
                for x in range(min(len(items), numDays) if fromFile else numDays)
            ]:
                daystr = day.strftime("%Y-%m-%d")
                entry = table.get(daystr, {"date": daystr})
                # update response only for real requests if not first day which was already queried
                if not fromFile and day != startDay:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=day,
                        endDay=day,
                        devType="ev_charger",
                    )
                    # get first item from breakdown list for single day queries
                    item = next(iter(resp.get("power") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                # add useful totals here
                            }
                        )
                entry.update(
                    {
                        "date": daystr,
                        # add useful totals here
                    }
                )
                table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s ev_charger energy for %s",
                        self.apisession.nickname,
                        daystr,
                    )
        if showProgress:
            self._logger.info(
                "Received api %s ev_charger energy for period",
                self.apisession.nickname,
            )

    # Add pps stats for solarbank_pps energies
    if SolixDeviceType.SOLARBANK_PPS.value in devTypes:
        # This has no useful daily totals, breakdown is in interval values
        justify_daytotals = False
        if fromFile:
            # first try file with device SN
            if not (
                resp := (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_pps']}_{deviceSn}_{siteId}.json"
                    )
                ).get("data", {})
            ):
                resp = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_pps']}_{siteId}.json"
                    )
                ).get("data", {})
        else:
            resp = await self.energy_analysis(
                siteId=siteId,
                deviceSn=deviceSn,
                rangeType="week",
                startDay=startDay,
                endDay=startDay + timedelta(days=numDays - 1),
                devType="pps",
            )
        items = resp.get("power") or []
        # power unit is incorrectly wh, but values are kWh
        # unit = resp.get("power_unit") or ""
        unit = "kwh"
        t_unit = resp.get("total_energy_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                rods = item.get("rods") or []
                entry.update(
                    {
                        "date": daystr,
                        "battery_charge": convertToKwh(
                            val=item.get("value") or None, unit=unit
                        ),
                        # Extract charge breakdown from interval
                        "grid_to_battery": convertToKwh(
                            val=(
                                (
                                    str(
                                        float(d.get("to") or 0)
                                        - float(d.get("from") or 0)
                                    )
                                    if d.get("to")
                                    else None
                                )
                                if (
                                    d := (
                                        [
                                            d
                                            for d in rods
                                            if d.get("source_type") == "grid"
                                        ]
                                        or [{}]
                                    )[0]
                                )
                                else None
                            ),
                            unit=unit,
                        ),
                        "solar_to_battery": convertToKwh(
                            val=(
                                (
                                    str(
                                        float(d.get("to") or 0)
                                        - float(d.get("from") or 0)
                                    )
                                    if d.get("to")
                                    else None
                                )
                                if (
                                    d := (
                                        [
                                            d
                                            for d in rods
                                            if d.get("source_type") == "on-board-solar"
                                        ]
                                        or [{}]
                                    )[0]
                                )
                                else None
                            ),
                            unit=unit,
                        ),
                        "3rd_party_pv_to_bat": convertToKwh(
                            val=(
                                (
                                    str(
                                        float(d.get("to") or 0)
                                        - float(d.get("from") or 0)
                                    )
                                    if d.get("to")
                                    else None
                                )
                                if (
                                    d := (
                                        [
                                            d
                                            for d in rods
                                            if d.get("source_type") == "third-solar"
                                        ]
                                        or [{}]
                                    )[0]
                                )
                                else None
                            ),
                            unit=unit,
                        ),
                    }
                )
                table.update({daystr: entry})
        # Add total statistics to table if not device breakdown
        if not deviceSn and (stats := resp.get("statistics")):
            table["statistics"] = stats
        # No additional useful data available in totals for now
        if justify_daytotals and table:
            for day in [
                startDay + timedelta(days=x)
                for x in range(min(len(items), numDays) if fromFile else numDays)
            ]:
                daystr = day.strftime("%Y-%m-%d")
                entry = table.get(daystr, {"date": daystr})
                # update response only for real requests if not first day which was already queried
                if not fromFile and day != startDay:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=day,
                        endDay=day,
                        devType="pps",
                    )
                    # get first item from breakdown list for single day queries
                    item = next(iter(resp.get("power") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                # add useful totals here
                            }
                        )
                entry.update(
                    {
                        "date": daystr,
                        # add useful totals here
                    }
                )
                table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s pps energy for %s",
                        self.apisession.nickname,
                        daystr,
                    )
        if showProgress:
            self._logger.info(
                "Received api %s pps energy for period",
                self.apisession.nickname,
            )
    else:
        # Always Add solar production which contains percentages if not solarbank_pps
        # solarbank_pps does not provide percentages for now
        # get first data period from file or api
        justify_daytotals = bool(dayTotals)
        if fromFile:
            # first try file with device SN
            if not (
                resp := (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_solar_production']}_{deviceSn}_{siteId}.json"
                    )
                ).get("data", {})
            ):
                resp = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_solar_production']}_{siteId}.json"
                    )
                ).get("data", {})
        else:
            resp = await self.energy_analysis(
                siteId=siteId,
                deviceSn=deviceSn,
                rangeType="week",
                startDay=startDay,
                endDay=startDay
                if justify_daytotals
                else startDay + timedelta(days=numDays - 1),
                devType="solar_production",
            )
        items = resp.get("power") or []
        # power unit is incorrectly wh, but values are kWh
        # unit = resp.get("power_unit") or ""
        unit = "kwh"
        t_unit = resp.get("total_energy_unit") or ""
        # for file usage ensure that last item is used if today is included
        start = (
            len(items) - 1
            if fromFile and datetime.now().astimezone().date() == startDay.date()
            else 0
        )
        for idx, item in enumerate(items[start : start + numDays]):
            if fromFile:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr:
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        "solar_production": convertToKwh(
                            val=item.get("value") or None, unit=unit
                        ),
                    }
                )
                table.update({daystr: entry})
        # Solarbank charge and percentages are only received as total value for given interval. If requested, make daily queries for given interval
        if justify_daytotals and table:
            for day in [
                startDay + timedelta(days=x)
                for x in range(min(len(items), numDays) if fromFile else numDays)
            ]:
                daystr = day.strftime("%Y-%m-%d")
                entry = table.get(daystr, {"date": daystr})
                # update response only for real requests if not first day which was already queried
                if not fromFile and day != startDay:
                    resp = await self.energy_analysis(
                        siteId=siteId,
                        deviceSn=deviceSn,
                        rangeType="week",
                        startDay=day,
                        endDay=day,
                        devType="solar_production",
                    )
                    # get first item from breakdown list for single day queries
                    item = next(iter(resp.get("power") or []), {})
                    if daystr == item.get("time"):
                        entry.update(
                            {
                                "date": daystr,
                                "solar_production": convertToKwh(
                                    val=item.get("value") or None, unit=unit
                                ),
                            }
                        )
                entry.update(
                    {
                        "date": daystr,
                        "battery_charge": convertToKwh(
                            val=resp.get("charge_total") or None, unit=t_unit
                        ),
                        "solar_to_grid": convertToKwh(
                            val=resp.get("solar_to_grid_total") or None, unit=t_unit
                        ),
                        "solar_to_battery": convertToKwh(
                            val=resp.get("solar_to_battery_total") or None, unit=t_unit
                        ),
                        "solar_to_home": convertToKwh(
                            val=resp.get("solar_to_home_total") or None, unit=t_unit
                        ),
                        "battery_percentage": convertToKwh(
                            val=resp.get("charging_pre") or None, unit=t_unit
                        ),
                        "solar_percentage": convertToKwh(
                            val=resp.get("electricity_pre") or None, unit=t_unit
                        ),
                        "other_percentage": convertToKwh(
                            val=resp.get("others_pre") or None, unit=t_unit
                        ),
                    }
                )
                table.update({daystr: entry})
                if showProgress:
                    self._logger.info(
                        "Received api %s solar_production energy for %s",
                        self.apisession.nickname,
                        daystr,
                    )
        if showProgress:
            self._logger.info(
                "Received api %s solar_production energy for period",
                self.apisession.nickname,
            )
    return table


async def device_energy_daily(
    self: AnkerSolixApi,
    deviceSn: str,
    startDay: datetime | None = None,
    numDays: int = 1,
    fromFile: bool = False,
    showProgress: bool = False,
) -> dict:
    """Fetch daily device Energy data for given interval and provide it in a table format dictionary.

    Example:
    {"2026-09-29":{"date":"2026-09-29","import_energy":"0.27","export_energy":"0.33","ac_consumed":"0.27","dc_consumed":"0.06","ac_charged":"0.27","dc_charged":"0","pv_yield":"0"},
     "2026-09-30":{"date":"2026-09-30","import_energy":"0.12","export_energy":"0.14","ac_consumed":"0.11","dc_consumed":"0.03","ac_charged":"0.12","dc_charged":"0","pv_yield":"0"}}

    """

    table = {}
    today = datetime.combine(datetime.now(), datetime.min.time()).astimezone()
    if not isinstance(startDay, datetime):
        startDay = today
    startDay = startDay.astimezone()
    future = today + timedelta(days=7)
    # check daily range and limit to 1 year max and avoid future days in more than 1 week
    if startDay > future:
        startDay = future
        numDays = 1
    elif (startDay + timedelta(days=numDays)) > future:
        numDays = (future - startDay).days + 1
    numDays = min(366, max(1, numDays))
    # calculate how many months must be queried
    endDay = startDay + timedelta(days=numDays - 1)
    # limit to single query for file usage or if week option can be used
    months = (
        1
        if fromFile or numDays <= 7
        else (endDay.year - startDay.year) * 12 + (endDay.month - startDay.month) + 1
    )
    for month in range(months):
        # get data period from file or api
        if fromFile:
            resp = (
                await self.apisession.loadFromFile(
                    Path(self.testDir())
                    / f"{API_FILEPREFIXES['energy_device']}_{deviceSn}.json"
                )
            ).get("data", {})
        else:
            # Optimize query: week provides 7 days from start day, month provides full month from 1st day
            resp = await self.device_energy_analysis(
                deviceSn=deviceSn,
                rangeType="week" if numDays <= 7 else "month",
                startDay=startDay
                if numDays <= 7
                else datetime.fromisoformat(
                    f"{startDay.year + (startDay.month + month) // 12:04d}-{(startDay.month + month) % 12:02d}-01"
                ),
                endDay=endDay,
            )
        unit = resp.get("energy_unit") or "kwh"
        items = resp.get("data_trend") or []
        # for file usage ensure that last valid item is used for today if included
        fake_date = False
        if fromFile and startDay <= today <= endDay:
            past_days = (today - startDay).days + 1
            available = len([item for item in items if item.get("power", "0") != "0"])
            if len(items) >= past_days >= available > 0:
                # increase start date to match last available with today
                numDays += available - past_days
                startDay = endDay - timedelta(days=numDays - 1)
                fake_date = True
            elif 0 < past_days < available:
                items = items[available - past_days :]
                fake_date = True
            elif past_days <= 0 < len(items) - available:
                items = items[available:]
                fake_date = True
        for idx, item in enumerate(items):
            if fake_date:
                daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
            else:
                daystr = item.get("time")
            if daystr and (
                startDay.strftime("%Y-%m-%d") <= daystr <= endDay.strftime("%Y-%m-%d")
            ):
                entry = table.get(daystr, {"date": daystr})
                entry.update(
                    {
                        "date": daystr,
                        "import_energy": convertToKwh(
                            val=item.get("import_energy") or None, unit=unit
                        ),
                        "export_energy": convertToKwh(
                            val=item.get("export_energy") or None, unit=unit
                        ),
                        "ac_consumed": convertToKwh(
                            val=item.get("ac_consume") or None, unit=unit
                        ),
                        "dc_consumed": convertToKwh(
                            val=item.get("dc_consume") or None, unit=unit
                        ),
                        "ac_charged": convertToKwh(
                            val=item.get("ac_charging") or None, unit=unit
                        ),
                        "dc_charged": convertToKwh(
                            val=item.get("dc_charging") or None, unit=unit
                        ),
                        "solar_production": convertToKwh(
                            val=item.get("pv_input") or None, unit=unit
                        ),
                    }
                )
                table.update({daystr: entry})
        if showProgress:
            self._logger.info(
                "Received api %s device energy for %s",
                self.apisession.nickname,
                "period" if months == 1 else f"month {month + 1}",
            )
    return table


async def energy_analysis(
    self: AnkerSolixApi,
    siteId: str,
    deviceSn: str,
    rangeType: str | None = None,
    startDay: datetime | None = None,
    endDay: datetime | None = None,
    devType: str | None = None,
) -> dict:
    """Fetch Energy data for given device and optional time frame.

    siteId: site ID of device
    deviceSn: Device to fetch data # This does not really matter since system level data provided, but field is mandatory
    rangeType: "day" | "week" | "month | "year"
    startTime: optional start Date and time, day | week (YYYY-MM-DD), month (YYYY-MM) or year (YYYY)
    endTime: optional end Date and time
    devType: "solar_production" | "solar_production_[pv1-pv4|microinverter]" | "solarbank" | "home_usage" | "grid" | "pps" | "ev_charger"
    Example Data for solar_production:
    {'power': [{'time': '2023-10-01', 'value': '3.67'}, {'time': '2023-10-02', 'value': '3.29'}, {'time': '2023-10-03', 'value': '0.55'}],
    'charge_trend': None, 'charge_level': [], 'power_unit': 'wh', 'charge_total': '3.67', 'charge_unit': 'kwh', 'discharge_total': '3.11', 'discharge_unit': 'kwh',
    'charging_pre': '0.49', 'electricity_pre': '0.51', 'others_pre': '0',
    'statistics': [{'type': '1', 'total': '7.51', 'unit': 'kwh'}, {'type': '2', 'total': '7.49', 'unit': 'kg'}, {'type': '3', 'total': '3.00', 'unit': '€'}],
    'battery_discharging_total': '', 'solar_to_grid_total': '', 'grid_to_home_total': '', 'ac_out_put_total': '', 'home_usage_total': '', 'solar_total': '17.3105',
    'forecast_total': "4.49",'trend_unit': 'w', 'battery_to_home_total': '', 'smart_plug_info': {'smartplug_list': [],'total_power': '0.00'},
    'forecast_trend': [{'time': '02:00','value': '0.00','rods': null},{'time': '03:00','value': '0.00','rods': null}]}
    Responses for solar_production:
    Daily: Solar Energy, Extra Totals: charge, discharge, overall stats (Energy, CO2, Money), 3 x percentage share, solar_to_grid, solar_to_home, solar_to_battery
    Responses for solar_production_*:
    Daily: Solar Energy
    Responses for solarbank:
    Daily: Discharge Energy, Extra Totals: charge, discharge, ac_socket, battery_to_home, grid_to_battery, third_party_pv_to_bat
    Responses for home_usage:
    Daily: Home Usage Energy, Extra Totals: discharge, grid_to_home, battery_to_home, smart_plugs, solar_to_home
    Responses for grid:
    Daily: solar_to_grid, grid_to_home, Extra Totals: grid_to_battery, grid_imported, third_party_pv_to_grid
    """
    startDay = (
        startDay.astimezone()
        if isinstance(startDay, datetime)
        else datetime.today().astimezone()
    )
    data = {
        "site_id": siteId,
        "device_sn": deviceSn,
        "device_type": devType
        if (
            devType
            in [
                "solar_production",
                "solarbank",
                "home_usage",
                "grid",
                "pps",
                "ev_charger",
            ]
            or "solar_production_" in devType
        )
        else "solar_production",
        "type": rangeType if rangeType in ["week", "month", "year"] else "day",
        "start_time": startDay.strftime(
            "%Y-%m"
            if rangeType == "month"
            else "%Y"
            if rangeType == "year"
            else "%Y-%m-%d"
        ),
        "end_time": ""
        if not isinstance(endDay, datetime)
        else endDay.astimezone().strftime(
            "%Y-%m"
            if rangeType == "month"
            else "%Y"
            if rangeType == "year"
            else "%Y-%m-%d"
        ),
    }
    resp = await self.apisession.request(
        "post", API_ENDPOINTS["energy_analysis"], json=data
    )
    return resp.get("data") or {}


async def device_energy_analysis(
    self: AnkerSolixApi,
    deviceSn: str,
    rangeType: str | None = None,
    startDay: datetime | None = None,
    endDay: datetime | None = None,
) -> dict:
    """Fetch Energy data for given device and optional time frame.

    deviceSn: Device to fetch data
    rangeType: "day" | "week" | "month | "year"
    startTime: optional start date, day | week (YYYY-MM-DD), month (YYYY-MM) or year (YYYY)
    endTime: optional end date
    Example Data for weekly:
    {"data_trend": [
        {"time":"2026-09-25","power":"","import_energy":"0.27","export_energy":"0.33","ac_consume":"0.27","dc_consume":"0.06","ac_charging":"0.27","dc_charging":"0","pv_input":"0"},
        {"time":"2026-09-26","power":"","import_energy":"0.12","export_energy":"0.14","ac_consume":"0.11","dc_consume":"0.03","ac_charging":"0.12","dc_charging":"0","pv_input":"0"},
        {"time":"2026-09-27","power":"0","import_energy":"0","export_energy":"0","ac_consume":"0","dc_consume":"0","ac_charging":"0","dc_charging":"0","pv_input":"0"},
        {"time":"2026-09-28","power":"0","import_energy":"0","export_energy":"0","ac_consume":"0","dc_consume":"0","ac_charging":"0","dc_charging":"0","pv_input":"0"},
        {"time":"2026-09-29","power":"0","import_energy":"0","export_energy":"0","ac_consume":"0","dc_consume":"0","ac_charging":"0","dc_charging":"0","pv_input":"0"},
        {"time":"2026-09-30","power":"0","import_energy":"0","export_energy":"0","ac_consume":"0","dc_consume":"0","ac_charging":"0","dc_charging":"0","pv_input":"0"},
        {"time":"2026-10-01","power":"0","import_energy":"0","export_energy":"0","ac_consume":"0","dc_consume":"0","ac_charging":"0","dc_charging":"0","pv_input":"0"}],
    "period_export":"","period_import":"","lifetime_total_export":"","lifetime_l1_export":"","lifetime_l2_export":"","lifetime_l3_export":"",
    "lifetime_total_import":"","lifetime_l1_import":"","lifetime_l2_import":"","lifetime_l3_import":"","energy_unit":"kWh","power_unit":"W",
    "pps_total":{"ac_consume_total":"0.38","dc_consume_total":"0.09","ac_charging_total":"0.39","dc_charging_total":"0",
        "charging_total":"0.39","consume_total":"0.47","pv_input_total":"0"},
    "update_time":"1790433472"}
    """
    startDay = (
        startDay.astimezone()
        if isinstance(startDay, datetime)
        else datetime.today().astimezone()
    )
    data = {
        "device_sn": deviceSn,
        "type": rangeType if rangeType in ["week", "month", "year"] else "day",
        "start_time": startDay.strftime(
            "%Y-%m"
            if rangeType == "month"
            else "%Y"
            if rangeType == "year"
            else "%Y-%m-%d"
        ),
        "end_time": ""
        if not isinstance(endDay, datetime)
        else endDay.astimezone().strftime(
            "%Y-%m"
            if rangeType == "month"
            else "%Y"
            if rangeType == "year"
            else "%Y-%m-%d"
        ),
    }
    # Notes: The list items are fixed, depending on the type and the end_time is ignored for the item count
    # end_time may only be considered for the queried period total numbers
    # Ignore Api errors from endpoint which may fail if energy history not supported by device model...
    try:
        resp = await self.apisession.request(
            "post", API_ENDPOINTS["get_device_energy"], json=data
        )
    except AnkerSolixError:
        resp = {}
    return resp.get("data") or {}


async def home_load_chart(
    self: AnkerSolixApi, siteId: str, deviceSn: str | None = None
) -> dict:
    """Get home load chart data.

    Example data:
    {"data": []}
    """
    data = {"site_id": siteId}
    if deviceSn:
        data.update({"device_sn": deviceSn})
    resp = await self.apisession.request(
        "post", API_ENDPOINTS["home_load_chart"], json=data
    )
    return resp.get("data") or {}


async def refresh_pv_forecast(
    self: AnkerSolixApi,
    siteId: str,
    fromFile: bool = False,
) -> None:
    """Refresh the solar forecast data, max once per hour. It will only be done if energy details polled previously."""
    if not (site := self.sites.get(siteId) or {} if isinstance(siteId, str) else {}):
        return
    if not (energy := site.get("energy_details") or {}):
        return
    # Check if smart mode is active, use site info but also schedule info in devices if just enabled before it is reflected in site info
    smartmode = site.get("user_scene_mode") == SolarbankUsageMode.smart.value or [
        d
        for d in self.devices.values()
        if d.get("site_id") == siteId
        and (d.get("schedule") or {}).get("mode_type") == SolarbankUsageMode.smart.value
    ]
    # consider different timezone if recognized in energy data
    now = datetime.now().astimezone() + timedelta(
        seconds=site.get("energy_offset_tz") or 0
    )
    # get existing forecast information
    fcdetails = energy.get("pv_forecast_details") or {}
    # get last poll time or initialize with old date for first poll
    lastpoll = fcdetails.get("poll_time") or (now - timedelta(days=2)).strftime(
        "%Y-%m-%d %H:%M"
    )
    lastpoll = datetime.fromisoformat(lastpoll).astimezone()
    trend = fcdetails.get("trend") or []
    new_trend = []
    energy_today = energy.get("today") or {}
    # set the default produced solar fields depending on time and previous intraday polls
    produced = fcdetails.get("produced_hourly") or []
    produced_today = ""
    # fetch new forecast max once per hour or if missing, but only if smartmode active
    if smartmode and (
        lastpoll.date() != now.date() or lastpoll.hour != now.hour or not trend
    ):
        self._logger.debug("Getting api %s solar forecast", self.apisession.nickname)
        # new trend query will provide only up to 24 hours in advance, first entry is next full hour with forecast of current hour
        # queries provide also 00:00 at end of day, which is duplicate of first slot next day
        # total forecast is summary of all 24 future hours, not split per queried day
        trend_unit = ""
        for day in range(2 if now.hour > 0 else 1):
            checkdate = now + timedelta(days=day)
            if fromFile:
                # use the same file twice for testing
                data = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_solar_production']}_today_{siteId}.json"
                    )
                ).get("data") or {}
            else:
                data = await self.energy_analysis(
                    siteId=siteId,
                    deviceSn="",
                    rangeType="day",
                    devType="solar_production",
                    startDay=checkdate,
                    endDay=checkdate,
                )
            trend_unit = data.get("trend_unit") or ""
            trend_unit = str(trend_unit).lower()
            decimals = 2 if "k" in trend_unit else 0
            if day == 0:
                # refresh todays production data
                produced_today = data.get("solar_total") or ""
                # init hourly data with 0
                produced = [
                    {
                        "timestamp": f"{checkdate.strftime('%Y-%m-%d')} 00:00",
                        "power": f"{0:.{decimals}f}",
                    }
                ]
                # extract and accumulate hourly production values for today
                unit = data.get("power_unit") or ""
                unit = str(unit).lower()
                for h in range(now.hour + 1):
                    # summarize and normalize hourly production to trend unit
                    starttime = time(hour=h, minute=1).strftime("%H:%M")
                    endtime = time(hour=h + 1).strftime("%H:%M") if h < 23 else "24:00"
                    # Add empty power for hours that have no values, future hours will be skipped by loop
                    if values := [
                        float(slot.get("value"))
                        for slot in data.get("power") or []
                        if starttime < (slot.get("time") or "") <= endtime
                        and str(slot.get("value")).replace(".", "", 1).isdigit()
                    ]:
                        hourly = mean(values) * (
                            1000
                            if "k" in unit and "k" not in trend_unit
                            else 0.001
                            if "k" in trend_unit and "k" not in unit
                            else 1
                        )
                    else:
                        hourly = None
                    produced.append(
                        {
                            "timestamp": " ".join(
                                [
                                    (
                                        checkdate
                                        if h < 23
                                        else checkdate + timedelta(days=1)
                                    ).strftime("%Y-%m-%d"),
                                    endtime if h < 23 else "00:00",
                                ]
                            ),
                            "power": "" if hourly is None else f"{hourly:.{decimals}f}",
                        }
                    )
            new_trend += [
                {
                    "timestamp": " ".join(
                        [checkdate.strftime("%Y-%m-%d"), slot.get("time") or ""]
                    ),
                    "power": f"{float(slot.get('value')):.{decimals}f}"
                    if str(slot.get("value")).replace(".", "", 1).isdigit()
                    else "",
                }
                for slot in data.get("forecast_trend") or []
            ]
            fcdetails["forecast_24h"] = data.get("forecast_total") or ""
            # remove last timestamp of 00:00 if smaller than previous to avoid duplicates with next day
            if ((new_trend[-1:] or [{}])[0].get("timestamp") or "") < (
                (new_trend[-2:-1] or [{}])[0].get("timestamp") or ""
            ) or len(new_trend) == 1:
                new_trend = new_trend[:-1]
        # update fields that may change from new fetch
        fcdetails["trend_unit"] = trend_unit.upper()
        fcdetails["local_time"] = data.get("local_time") or ""
        fcdetails["poll_time"] = now.strftime("%Y-%m-%d %H:%M")
        lastpoll = now
        # clear timestamp for this hour trend to force update of extracted values after new fetch
        fcdetails.pop("time_this_hour", None)
    # keep old trend of today and update only the provided trend slots
    old_trend = fcdetails.get("trend") or []
    checkdate = now.replace(hour=0, minute=0).strftime("%Y-%m-%d %H:%M")
    new_start = (new_trend[:1] or [{}])[0].get("timestamp") or ""
    unit = fcdetails.get("trend_unit") or ""
    decimals = 2 if "k" in unit.lower() else 0
    trend = [
        slot
        for slot in old_trend
        if (ot := slot.get("timestamp") or "") >= checkdate
        and (not new_start or ot < new_start)
    ]
    trend += new_trend
    fcdetails["trend"] = trend
    # extract remaining energy for today, use full hours and fraction of current hour from trend
    fullhour = (now + timedelta(hours=2)).replace(minute=0).strftime("%Y-%m-%d %H:%M")
    endtime = (
        (now + timedelta(days=1)).replace(hour=0, minute=0).strftime("%Y-%m-%d %H:%M")
    )
    remain_kwh = sum(
        [
            float(slot.get("power"))
            for slot in trend
            if fullhour <= str(slot.get("timestamp")) <= endtime
            and str(slot.get("power")).replace(".", "", 1).isdigit()
        ]
    ) / (1 if "k" in str(unit).lower() else 1000)
    # assume fraction of actual hour for remaing calculation
    actual_kwh = (
        sum(
            [
                float(slot.get("power"))
                for slot in trend
                if (now + timedelta(hours=1))
                .replace(minute=0)
                .strftime("%Y-%m-%d %H:%M")
                == str(slot.get("timestamp"))
                and str(slot.get("power")).replace(".", "", 1).isdigit()
            ]
        )
    ) / (1 if "k" in str(unit).lower() else 1000)
    fcdetails["remaining_today"] = (
        (f"{remain_kwh + (actual_kwh * (60 - now.minute) / 60):.2f}") if trend else ""
    )
    # set actual production for today depending on previous polls
    if not produced_today:
        # reset actual energy data if last poll was yesterday, otherwise use previous data
        if lastpoll.strftime("%Y-%m-%d") < now.strftime("%Y-%m-%d"):
            produced_today = "0"
        else:
            # initialize production with previous value to calculate difference
            produced_today = fcdetails.get("produced_today") or ""
    # update solar production data from more frequent daily energy data if higher
    if (
        produced_today.replace(".", "", 1).isdigit()
        and energy_today.get("date") <= now.strftime("%Y-%m-%d")
        and str(solar_prod := energy_today.get("solar_production") or "")
        .replace(".", "", 1)
        .isdigit()
        and float(solar_prod) >= float(produced_today)
    ):
        thishour = (
            (now + timedelta(hours=1)).replace(minute=0).strftime("%Y-%m-%d %H:%M")
        )
        # get slot of actual hour and add missing energy or new slot while hour within existing trend range
        if slot := (
            [
                s
                for s in produced
                if thishour == str(s.get("timestamp"))
                and str(s.get("power")).replace(".", "", 1).isdigit()
            ][-1:]
            or [{}]
        )[0]:
            # do inplace update with normalized unit conversion
            value = (
                (float(solar_prod) - float(produced_today))
                if energy_today.get("date") == now.strftime("%Y-%m-%d")
                else float(produced_today)
            )
            slot["power"] = (
                f"{float(slot['power']) + value * (1 if 'k' in unit.lower() else 1000):.{decimals}f}"
            )
        # add new production slot while within trend range if smart mode disabled temporarily without new hourly queries
        elif produced and (
            (produced[-1:] or [{}])[0].get("timestamp") or ""
        ) < thishour <= ((trend[-1:] or [{}])[0].get("timestamp") or ""):
            produced.append(
                {
                    "timestamp": thishour,
                    "power": (
                        f"{(float(solar_prod) - float(produced_today)) * (1 if 'k' in unit.lower() else 1000):.{decimals}f}"
                    ),
                }
            )
            # sanitize produced hourly data for today only
            produced = [
                slot
                for slot in produced
                if slot.get("timestamp")
                >= now.replace(hour=0, minute=0).strftime("%Y-%m-%d %H:%M")
            ]
        # update last production value for next refresh
        produced_today = solar_prod
    fcdetails["produced_hourly"] = produced
    fcdetails["produced_today"] = produced_today
    # set initial production prior first trend value for better completion of total forecast for today
    # otherwise forecast for today is only calculated from trend values
    fcdetails["produced_initially"] = (
        "0"
        if "00:00" in (ts := (trend[:1] or [{}])[0].get("timestamp") or "")
        else f"{sum([float(slot.get('power')) for slot in produced if str(slot.get('timestamp')) < ts and str(slot.get('power')).replace('.', '', 1).isdigit()]) / (1 if 'k' in unit.lower() else 1000):.2f}"
    )
    # calculate total forecast of today
    daily_kwh = sum(
        [
            float(slot.get("power"))
            for slot in trend
            if now.replace(hour=0, minute=0).strftime("%Y-%m-%d %H:%M")
            < str(slot.get("timestamp"))
            <= (now + timedelta(days=1))
            .replace(hour=0, minute=0)
            .strftime("%Y-%m-%d %H:%M")
            and str(slot.get("power")).replace(".", "", 1).isdigit()
        ]
    ) / (1 if "k" in unit.lower() else 1000)
    fcdetails["forecast_today"] = (
        (f"{daily_kwh + float(fcdetails.get('produced_initially')):.2f}")
        if trend
        else ""
    )
    # calculate available forecast of tomorrow (incomplete most of the time)
    daily_kwh = sum(
        [
            float(slot.get("power"))
            for slot in trend
            if (now + timedelta(days=1))
            .replace(hour=0, minute=0)
            .strftime("%Y-%m-%d %H:%M")
            < str(slot.get("timestamp"))
            <= (now + timedelta(days=2))
            .replace(hour=0, minute=0)
            .strftime("%Y-%m-%d %H:%M")
            and str(slot.get("power")).replace(".", "", 1).isdigit()
        ]
    ) / (1 if "k" in unit.lower() else 1000)
    fcdetails["forecast_tomorrow"] = f"{daily_kwh:.2f}" if trend else ""
    # update data in site energy details
    energy["pv_forecast_details"] = fcdetails
    site["energy_details"] = energy
    # extract the actual forecast for site
    self.extractSolarForecast(siteId=siteId)


async def get_energy_offset(
    self, siteId: str, offsetData: dict | None = None, fromFile: bool = False
) -> dict:
    """Get the offset of energy data from local time."""
    # get existing offset data first to check if requery must be done
    if not isinstance(offsetData, dict):
        offsetData = {}
        if site := self.sites.get(siteId, {}):
            offsetData["energy_valid_time"] = site.get("energy_valid_time") or ""
            offsetData["energy_offset_seconds"] = site.get("energy_offset_seconds")
            offsetData["energy_offset_tz"] = site.get("energy_offset_tz")
            offsetData["energy_offset_check"] = site.get("energy_offset_check")
    # verify last runtime and avoid re-query in less than 20 minutes since no new values available in energy stats
    if not (timestring := offsetData.get("energy_offset_check")) or (
        datetime.now().astimezone() - datetime.fromisoformat(timestring).astimezone()
    ) >= timedelta(minutes=20):
        self._logger.debug(
            "Updating api %s time offset from energy statistics of Solarbank_PPS site ID %s",
            self.apisession.nickname,
            siteId,
        )
        offset = timedelta(seconds=offsetData.get("energy_offset_seconds") or 0)
        validtime = datetime.now().astimezone() + offset
        source = "pps"
        # check for initial or updated min offset, using SOC value in pps data because that should never be 0 for a valid timestamp
        future = ""
        # check +/- 1 day to find last valid SOC timestamp in real data before invalid SOC entry of 0 %
        for diff in [1, 0, -1] if offset.total_seconds() == 0 and not fromFile else [0]:
            checkdate = validtime + timedelta(days=diff)
            self._logger.debug(
                "Checking api %s %s data of %s",
                self.apisession.nickname,
                source,
                checkdate.strftime("%Y-%m-%d"),
            )
            if fromFile:
                data = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES[f'energy_{source}']}_today_{siteId}.json"
                    )
                ).get("data") or {}
            else:
                data = await self.energy_analysis(
                    siteId=siteId,
                    deviceSn="",
                    rangeType="day",
                    startDay=checkdate,
                    endDay=checkdate,
                    devType=source,
                )
            # generate list of data timestamps different from power 0 and pick last one, exclude 24:00 slots since duplicates of next day 00:00
            if (
                soclist := [
                    item
                    for item in (data.get("charge_level") or [])
                    if (item.get("value") or "0") != "0"
                    and not str(item.get("time")).startswith("24:")
                ]
            ) and soclist[-1].get("time"):
                last = datetime.strptime(
                    checkdate.strftime("%Y-%m-%d") + soclist[-1].get("time"),
                    "%Y-%m-%d%H:%M",
                ).astimezone()
                future: datetime = last + timedelta(minutes=20)
                break
        # get min offset to first invalid timestamp to find best check time (smallest delay after new value from cloud)
        if future:
            offset = min(
                # use default offset 2 days for first calculation
                timedelta(days=2)
                if offset.total_seconds() == 0
                # reset offset if significantly higher, when previous last valid entry was not really the last one due to 0 value SOC entries
                or future - datetime.now().astimezone() > offset + timedelta(minutes=21)
                else offset,
                # set offset few seconds before future invalid time if smaller than previous offset
                future - datetime.now().astimezone() - timedelta(seconds=5),
            )
            validtime = datetime.now().astimezone() + offset
            # reuse last valid data from timestamp check to get values
            self._logger.debug(
                "Found valid api %s %s entries until %s",
                self.apisession.nickname,
                source,
                validtime.strftime("%Y-%m-%d %H:%M:%S"),
            )
        # set last check time more into past to ensure each run verifies until offset no longer increases
        if (
            future
            and not fromFile
            and (
                future - datetime.now().astimezone() - timedelta(seconds=5) < offset
                or offset.total_seconds == 0
            )
        ):
            offsetData["energy_offset_check"] = (
                datetime.now().astimezone() - timedelta(minutes=20)
            ).strftime("%Y-%m-%d %H:%M:%S")
        else:
            offsetData["energy_offset_check"] = (
                datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
            )
        offsetData["energy_valid_time"] = validtime.strftime("%Y-%m-%d %H:%M:%S")
        offsetData["energy_offset_seconds"] = round(offset.total_seconds())
        offsetData["energy_offset_tz"] = 1800 * round(
            round(offsetData["energy_offset_seconds"]) / 1800
        )
        # Add total statistics to data
        if stats := data.get("statistics"):
            offsetData["statistics"] = stats
    return offsetData


async def get_device_energy_offset(
    self, deviceSn: str, offsetData: dict | None = None, fromFile: bool = False
) -> dict:
    """Get the offset of device energy data from local time."""
    # get existing offset data first to check if requery must be done
    if not isinstance(offsetData, dict):
        offsetData = {}
        if device := self.devices.get(deviceSn, {}):
            offsetData["energy_valid_time"] = device.get("energy_valid_time") or ""
            offsetData["energy_offset_seconds"] = device.get("energy_offset_seconds")
            offsetData["energy_offset_tz"] = device.get("energy_offset_tz")
            offsetData["energy_offset_check"] = device.get("energy_offset_check")
            offsetData["energy_time"] = device.get("energy_time")
    # verify last runtime and avoid re-query in less than 20 minutes since no new values available in energy stats
    if not (timestring := offsetData.get("energy_offset_check")) or (
        datetime.now().astimezone() - datetime.fromisoformat(timestring).astimezone()
    ) >= timedelta(minutes=20):
        self._logger.debug(
            "Updating api %s time offset from device energy statistics of PPS SN %s",
            self.apisession.nickname,
            deviceSn,
        )
        offset = timedelta(seconds=offsetData.get("energy_offset_seconds") or 0)
        validtime = datetime.now().astimezone() + offset
        # check for initial or updated min offset, using total power values in data (this is not really reliable, since power could be 0)
        # Example for last valid data and first empty data, it seems the power value is "" for valid data and "0" for invalid data
        # {"time": "10:20:00","power": "","import_energy": "10","export_energy": "12","ac_consume": "10",
        #     "dc_consume": "2","ac_charging": "10","dc_charging": "0","pv_input": "0"},
        # {"time": "10:40:00","power": "0","import_energy": "0","export_energy": "0","ac_consume": "0",
        #     "dc_consume": "0","ac_charging": "0","dc_charging": "0","pv_input": "0"},
        future: datetime = None
        last: datetime = None
        # check +/- 1 day to find last valid data timestamp in real data before invalid data entry %
        for diff in [1, 0, -1] if offset.total_seconds() == 0 and not fromFile else [0]:
            checkdate = validtime + timedelta(days=diff)
            self._logger.debug(
                "Checking api %s device energy data of %s",
                self.apisession.nickname,
                checkdate.strftime("%Y-%m-%d"),
            )
            if fromFile:
                data = (
                    await self.apisession.loadFromFile(
                        Path(self.testDir())
                        / f"{API_FILEPREFIXES['energy_device']}_today_{deviceSn}.json"
                    )
                ).get("data") or {}
            else:
                data = await self.device_energy_analysis(
                    deviceSn=deviceSn,
                    rangeType="day",
                    startDay=checkdate,
                    endDay=checkdate,
                )
            # generate list of data timestamps different from power 0 and pick last one, exclude 24:00 slots since duplicates of next day 00:00
            if (
                datalist := [
                    item
                    for item in (data.get("data_trend") or [])
                    if item.get("power", "0") != "0"
                    and not str(item.get("time")).startswith("24:")
                ]
            ) and datalist[-1].get("time"):
                last = datetime.strptime(
                    checkdate.strftime("%Y-%m-%d") + datalist[-1].get("time"),
                    "%Y-%m-%d%H:%M:%S",
                ).astimezone()
                future = last + timedelta(minutes=20)
                break
        # get min offset to first invalid timestamp to find best check time (smallest delay after new value from cloud)
        if future:
            offset = min(
                # use default offset 2 days for first calculation
                timedelta(days=2)
                if offset.total_seconds() == 0
                # reset offset if significantly higher, when previous last valid entry was not really the last one due to 0 value SOC entries
                or future - datetime.now().astimezone() > offset + timedelta(minutes=21)
                else offset,
                # set offset few seconds before future invalid time if smaller than previous offset
                future - datetime.now().astimezone() - timedelta(seconds=5),
            )
            validtime = datetime.now().astimezone() + offset
            # reuse last valid data from timestamp check to get values
            self._logger.debug(
                "Found valid api %s device energy entries until %s",
                self.apisession.nickname,
                validtime.strftime("%Y-%m-%d %H:%M:%S"),
            )
        # set last check time more into past to ensure each run verifies until offset no longer increases
        if (
            future
            and not fromFile
            and (
                future - datetime.now().astimezone() - timedelta(seconds=5) < offset
                or offset.total_seconds == 0
            )
        ):
            offsetData["energy_offset_check"] = (
                datetime.now().astimezone() - timedelta(minutes=20)
            ).strftime("%Y-%m-%d %H:%M:%S")
        else:
            offsetData["energy_offset_check"] = (
                datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
            )
        offsetData["energy_valid_time"] = validtime.strftime("%Y-%m-%d %H:%M:%S")
        offsetData["energy_offset_seconds"] = round(offset.total_seconds())
        offsetData["energy_offset_tz"] = 1800 * round(
            round(offsetData["energy_offset_seconds"]) / 1800
        )
        # Add energy data update timestamp in local TZ
        update_time = int(
            (data.get("update_time") or 0)
            if not fromFile
            else (last.timestamp() - offsetData["energy_offset_tz"])
            if last
            else 0
        )
        offsetData["energy_time"] = (
            (
                datetime.fromtimestamp(update_time).astimezone()
                + timedelta(seconds=offsetData["energy_offset_tz"])
            ).strftime("%Y-%m-%d %H:%M:%S")
            if update_time
            else None
        )
    return offsetData


async def device_pv_energy_daily(
    self: AnkerSolixApi,
    deviceSn: str,
    startDay: datetime | None = None,
    numDays: int = 1,
    fromFile: bool = False,
    showProgress: bool = False,
) -> dict:
    """Fetch daily Energy data for given interval and provide it in a table format dictionary.

    Example data:
    {"2023-09-29": {"date": "2023-09-29", "solar_production": "1.21"},
    "2023-09-30": {"date": "2023-09-30", "solar_production": "3.07"}}
    """
    table = {}
    today = datetime.combine(datetime.now(), datetime.min.time()).astimezone()
    startDay = startDay.astimezone() if isinstance(startDay, datetime) else today
    future = today + timedelta(days=7)
    # check daily range and limit to 1 year max and avoid future days in more than 1 week
    if startDay > future:
        startDay = future
        numDays = 1
    elif (startDay + timedelta(days=numDays)) > future:
        numDays = (future - startDay).days + 1
    numDays = min(366, max(1, numDays))

    # get first data period from file or api
    if fromFile:
        resp = (
            await self.apisession.loadFromFile(
                Path(self.testDir())
                / f"{API_FILEPREFIXES['get_device_pv_statistics']}_{deviceSn}.json"
            )
        ).get("data", {})
    else:
        resp = await self.get_device_pv_statistics(
            deviceSn=deviceSn,
            rangeType="week",
            startDay=startDay,
            endDay=startDay + timedelta(days=numDays - 1),
        )
    for idx, item in enumerate(resp.get("energy", [])):
        daystr = (startDay + timedelta(days=idx)).strftime("%Y-%m-%d")
        entry = table.get(daystr, {"date": daystr})
        entry.update(
            {
                "date": daystr,
                "solar_production": None
                if item.get("energy") is None
                else str(item.get("energy")),
            }
        )
        table.update({daystr: entry})
    if showProgress:
        self._logger.info(
            "Received api %s device PV energy for period",
            self.apisession.nickname,
        )
    return table


async def get_device_pv_statistics(
    self: AnkerSolixApi,
    deviceSn: str,
    rangeType: str | None = None,
    startDay: datetime | None = None,
    endDay: datetime | None = None,
    version: str = "1",
) -> dict:
    """Get pv statistics data for an inverter device on a daily, weekly, monthly or yearly basis.

    - type is either day, week, month or year
    - start is the day (YYYY-MM-DD), month (YYYY-MM) or year (YYYY) in question
    - end is the last day of a week (YYYY-MM-DD), if the type is week
    - version seems to be always '1'

    Example data (type year):
    {'curve': [], 'energy':[
        {'money': 0, 'energy': 0, 'index': 1}, {'money': 0, 'energy': 0, 'index': 2},
        {'money': 0, 'energy': 15.35, 'index': 3}, {'money': 0, 'energy': 50.81, 'index': 4},
        {'money': 0, 'energy': 0, 'index': 5}, {'money': 0, 'energy': 0, 'index': 6},
        {'money': 0, 'energy': 0, 'index': 7}, {'money': 0, 'energy': 0, 'index': 8},
        {'money': 0, 'energy': 0, 'index': 9}, {'money': 0, 'energy': 0, 'index': 10},
        {'money': 0, 'energy': 0, 'index': 11}, {'money': 0, 'energy': 0, 'index': 12}],
    'energyUnit': 'kWh', 'solarGeneraion': 66.15, 'money': 0, 'moneyUnit': '', 'loadPercent': '',
    'ppsPercent': '', 'generationTime': 0, 'maxPower': 0}
    """

    rangeType = rangeType if rangeType in ["week", "month", "year"] else "day"
    startDay = (
        startDay.astimezone()
        if isinstance(startDay, datetime)
        else datetime.today().astimezone()
    )
    endDay = endDay.astimezone() if isinstance(endDay, datetime) else startDay
    data = {
        "sn": deviceSn,
        "type": rangeType,
        "start": startDay.strftime(
            "%Y-%m"
            if rangeType == "month"
            else "%Y"
            if rangeType == "year"
            else "%Y-%m-%d"
        ),
        "end": ""
        if not endDay
        else endDay.strftime(
            "%Y-%m"
            if rangeType == "month"
            else "%Y"
            if rangeType == "year"
            else "%Y-%m-%d"
        ),
        "version": version,
    }
    resp = await self.apisession.request(
        "post", API_ENDPOINTS["get_device_pv_statistics"], json=data
    )
    return resp.get("data") or {}


async def get_device_charge_order_stats(
    self: AnkerSolixApi,
    deviceSn: str,
    rangeType: str | None = None,
    startDay: datetime | None = None,
    endDay: datetime | None = None,
    fromFile: bool = False,
) -> dict:
    """Get EV charger order statistics on a weekly, monthly, yearly or total basis.

    - rangeType is either week, month, year or all
    - startDay is the day (YYYY-MM-DD) in question
    - endDay is to limit period, default is requested range type

    Example data:
    {"total_stats": {"charge_unit": "kWh","charge_total": 146.354,"charge_time": 325555,"charge_count": 7,"cost": 12.05,"cost_unit": "\u00a3",
      "cost_saving": 23.32,"co2_saving": 54.187,"co2_saveing_unit": "kg","mile_age": 871.86},
    "date_list": [
      {"date_number": 1,"date_range": {"start_date": "2026-02-01","end_date": "2026-02-01"},"date_stats": {
          "charge_unit": "kWh","charge_total": 42.238,"charge_time": 63266,"charge_count": 1,"cost": 3.29,"cost_unit": "\u00a3",
          "cost_saving": 8.99,"co2_saving": 15.629,"co2_saveing_unit": "kg","mile_age": 267.33}},
      {"date_number": 2,"date_range": {"start_date": "2026-02-02","end_date": "2026-02-02"},"date_stats": {
          "charge_unit": "kWh","charge_total": 19.524,"charge_time": 109642,"charge_count": 1,"cost": 1.68,"cost_unit": "\u00a3",
          "cost_saving": 4,"co2_saving": 7.228,"co2_saveing_unit": "kg","mile_age": 123.57}}]}
    """
    rangeType = rangeType if rangeType in ["week", "month", "year"] else "all"
    startDay = (
        startDay.astimezone()
        if isinstance(startDay, datetime)
        else datetime.today().astimezone()
    )
    endDay = endDay.astimezone() if isinstance(endDay, datetime) else startDay
    data = {
        "device_sn": deviceSn,
        "date_type": rangeType,
        "start_date": ""
        if not startDay or rangeType == "all"
        else startDay.strftime("%Y-%m-%d"),
        "end_date": ""
        if not endDay or rangeType == "all"
        else endDay.strftime("%Y-%m-%d"),
    }
    # get first data period from file or api
    if fromFile:
        resp = (
            await self.apisession.loadFromFile(
                Path(self.testDir())
                / f"{API_FILEPREFIXES['get_device_charge_order_stats']}_{rangeType}_{deviceSn}.json"
            )
        ).get("data", {})
    else:
        resp = await self.apisession.request(
            "post", API_ENDPOINTS["get_device_charge_order_stats"], json=data
        )
    data = resp.get("data") or {}
    if stats := data.get("total_stats"):
        self._update_dev({"device_sn": deviceSn, "total_stats": stats})
    return data
