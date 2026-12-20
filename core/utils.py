import math


def valid_coordinates(latitude, longitude):

    try:
        latitude = float(latitude)
        longitude = float(longitude)

        return (
            math.isfinite(latitude)
            and math.isfinite(longitude)
            and -90 <= latitude <= 90
            and -180 <= longitude <= 180
        )

    except (TypeError, ValueError):
        return False


def calculate_distance(user_lat, user_lon, bank_lat, bank_lon):

    if not valid_coordinates(user_lat, user_lon):
        return None

    if not valid_coordinates(bank_lat, bank_lon):
        return None

    user_lat = math.radians(float(user_lat))
    user_lon = math.radians(float(user_lon))

    bank_lat = math.radians(float(bank_lat))
    bank_lon = math.radians(float(bank_lon))

    lat_difference = bank_lat - user_lat
    lon_difference = bank_lon - user_lon

    h = (
        math.sin(lat_difference / 2) ** 2
        + math.cos(user_lat) * math.cos(bank_lat) * math.sin(lon_difference / 2) ** 2
    )

    h = min(1, max(0, h))

    earth_radius = 6371

    distance = 2 * earth_radius * math.asin(math.sqrt(h))

    return distance
