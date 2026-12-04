"""!vin VIN: decode one vehicle identification number with NHTSA vPIC, and
list recalls for that make, model and year. Both are free US government APIs
with no key. A VIN describes a vehicle, never its owner."""
import asyncio
import re

from .common import LookupError_, failure, get_json, lines_text, one_word, rows

DECODE = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{}"
RECALLS = "https://api.nhtsa.gov/recalls/recallsByVehicle"
USAGE = "Use `!vin VIN` with one 17-character vehicle identification number, like `!vin 1HGCM82633A004352`."
SHAPE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")       # no I, O or Q in a VIN
WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
VALUES = {**{str(d): d for d in range(10)},
          **dict(zip("ABCDEFGH", range(1, 9))), **dict(zip("JKLMN", range(1, 6))), "P": 7, "R": 9,
          **dict(zip("STUVWXYZ", range(2, 10)))}
SHOWN_RECALLS = 5


def normalize(text):
    vin = one_word(text, USAGE).upper().replace("-", "")
    if not SHAPE.fullmatch(vin):
        raise LookupError_("That is not a VIN: it needs 17 letters and digits, with no I, O or Q. " + USAGE)
    return vin


def check_digit_ok(vin):
    """Position 9 is a check digit in North American VINs. Elsewhere it may
    not be, so a mismatch is reported, never refused."""
    total = sum(VALUES[ch] * weight for ch, weight in zip(vin, WEIGHTS))
    expected = "X" if total % 11 == 10 else str(total % 11)
    return vin[8] == expected


async def decode(vin):
    data = await get_json(DECODE.format(vin), params={"format": "json"})
    results = (data or {}).get("Results") or []
    if not results or not isinstance(results[0], dict):
        raise LookupError_(f"NHTSA has no record for {vin}.")
    return {k: v for k, v in results[0].items() if v not in (None, "", "Not Applicable")}


async def recalls(make, model, year):
    if not (make and model and year):
        return None
    data = await get_json(RECALLS, params={"make": make, "model": model, "modelYear": year}, missing={})
    return [r for r in (data or {}).get("results") or [] if isinstance(r, dict)]


def render(vin, car, found, checked):
    title = " ".join(p for p in (car.get("ModelYear"), car.get("Make"), car.get("Model"), car.get("Trim")) if p)
    engine = " ".join(p for p in (
        f"{car['DisplacementL'][:4]} L" if car.get("DisplacementL") else "",
        f"{car['EngineCylinders']} cylinders" if car.get("EngineCylinders") else "",
        car.get("FuelTypePrimary", "")) if p)
    plant = ", ".join(p for p in (car.get("PlantCity"), car.get("PlantState"), car.get("PlantCountry")) if p)
    lines = [f"VIN {vin}: {title or 'decoded'}"]
    lines += rows([("Manufacturer", car.get("Manufacturer")), ("Vehicle type", car.get("VehicleType")),
                   ("Body", car.get("BodyClass")), ("Doors", car.get("Doors")), ("Engine", engine),
                   ("Drive", car.get("DriveType")), ("Transmission", car.get("TransmissionStyle")),
                   ("Plant", plant), ("Series", car.get("Series"))])
    code = str(car.get("ErrorCode", "0")).split(",")[0].strip()
    if code not in ("", "0"):
        lines.append("NHTSA note: " + str(car.get("ErrorText", "")).split(";")[0][:200])
    if not checked:
        lines.append("The check digit (position 9) does not match. Outside North America that can be normal; otherwise the VIN may be mistyped.")
    if found is None:
        lines.append("Recalls: not checked (make, model or year unknown).")
    elif not found:
        lines.append("Recalls: none listed for this make, model and year.")
    else:
        lines.append(f"Recalls for this make, model and year: {len(found)} (check the VIN at nhtsa.gov/recalls for this exact vehicle)")
        for r in found[:SHOWN_RECALLS]:
            lines += rows([(f"- {r.get('NHTSACampaignNumber', '?')} ({r.get('ReportReceivedDate', '')[:10]})",
                            r.get("Component") or r.get("Summary"))])
    lines.append("Source: NHTSA vPIC and recalls APIs. A VIN describes the vehicle, not its owner.")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        vin = normalize(text)
        car = await decode(vin)
        try:
            found = await recalls(car.get("Make"), car.get("Model"), car.get("ModelYear"))
        except (LookupError_, OSError, asyncio.TimeoutError):
            found = None
        return render(vin, car, found, check_digit_ok(vin))
    except Exception as e:
        return failure("The VIN lookup", e)
