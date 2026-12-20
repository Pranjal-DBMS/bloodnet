// ==========================================
// 1. AUTOMATIC LOCATION AND ADDRESS AUTOFILL
// ==========================================

const locate = document.querySelector('#locate');

const lat = document.querySelector('#id_latitude');
const lon = document.querySelector('#id_longitude');

const locationStatus = document.querySelector(
    '#location-status'
);

function showLocationStatus(message, isError = false) {

    if (locationStatus) {

        locationStatus.textContent = message;

        locationStatus.style.color = isError
            ? '#dc2626'
            : '#15803d';
    }
}

function fillField(id, value) {

    const field = document.getElementById(id);

    if (field && value !== undefined && value !== null
        && value !== '') {

        field.value = value;

        field.dispatchEvent(
            new Event('change', { bubbles: true })
        );
    }
}

if (locate && lat && lon) {

    locate.hidden = false;

    locate.onclick = () => {

        if (!navigator.geolocation) {

            showLocationStatus(
                'Your browser does not support geolocation.',
                true
            );

            return;
        }

        locate.disabled = true;

        locate.textContent = 'Detecting location...';

        showLocationStatus(
            'Please allow location access.'
        );

        navigator.geolocation.getCurrentPosition(

            async (position) => {

                const latitude = position.coords.latitude;

                const longitude = position.coords.longitude;

                lat.value = latitude;
                lon.value = longitude;

                showLocationStatus(
                    'Coordinates detected. Fetching address...'
                );

                try {

                    const params = new URLSearchParams({
                        lat: latitude,
                        lon: longitude
                    });

                    const response = await fetch(
                        `/api/reverse-geocode/?${params}`
                    );

                    const data = await response.json();

                    if (!response.ok || !data.success) {

                        throw new Error(
                            data.message || 'Address not found.'
                        );
                    }

                    fillField('id_address', data.address);

                    fillField('id_city', data.city);

                    fillField('id_state', data.state);

                    fillField('id_pincode', data.pincode);

                    showLocationStatus(
                        `Address detected. GPS accuracy: approximately ` +
                        `${Math.round(position.coords.accuracy)} metres. ` +
                        `Please verify your address before submitting.`
                    );

                } catch (error) {

                    showLocationStatus(
                        'Coordinates saved. ' + error.message,
                        true
                    );

                } finally {

                    locate.disabled = false;

                    locate.textContent = 'Use my location';
                }
            },

            (error) => {

                let message = 'Unable to detect location.';

                if (error.code === 1) {

                    message = 'Location permission denied.';

                } else if (error.code === 2) {

                    message = 'Location information unavailable.';

                } else if (error.code === 3) {

                    message = 'Location request timed out.';
                }

                showLocationStatus(
                    message + ' Please enter your address manually.',
                    true
                );

                locate.disabled = false;

                locate.textContent = 'Use my location';
            },

            {
                enableHighAccuracy: true,
                timeout: 20000,
                maximumAge: 0
            }
        );
    };
}

// ==========================================
// 2. NEARBY BLOOD BANK SEARCH — HAVERSINE
// ==========================================

function calculateDistance(
    userLat,
    userLon,
    bankLat,
    bankLon
) {

    const rad = value => value * Math.PI / 180;

    const latDifference = rad(bankLat - userLat);

    const lonDifference = rad(bankLon - userLon);

    const h =
        Math.sin(latDifference / 2) ** 2
        +
        Math.cos(rad(userLat))
        *
        Math.cos(rad(bankLat))
        *
        Math.sin(lonDifference / 2) ** 2;

    return 6371 * 2 * Math.asin(
        Math.sqrt(Math.min(1, Math.max(0, h)))
    );
}


// Event delegation

document.addEventListener('click', (event) => {

    const nearbyButton = event.target.closest('#nearby');

    if (!nearbyButton) return;

    if (nearbyButton.disabled) return;

    if (!navigator.geolocation) {

        alert('Geolocation is not supported.');

        return;
    }

    const originalText = nearbyButton.textContent;

    nearbyButton.disabled = true;

    nearbyButton.textContent = 'Finding nearby blood banks...';

    const resetButton = () => {

        nearbyButton.disabled = false;

        nearbyButton.textContent = originalText;
    };


    navigator.geolocation.getCurrentPosition(

        (position) => {

            try {

                // Stop if HTMX has replaced the button

                if (!nearbyButton.isConnected) return;

                const userLat = position.coords.latitude;

                const userLon = position.coords.longitude;

                const results = nearbyButton.closest('#results');

                const tbody = results?.querySelector('tbody');

                if (!tbody) return;

                const rows = [
                    ...tbody.querySelectorAll('tr[data-lat]')
                ];

                if (!rows.length) {

                    alert('No blood banks found.');

                    return;
                }


                // Calculate distance for every bank

                const bankDistances = rows.map(row => {

                    const rawLat = row.dataset.lat;

                    const rawLon = row.dataset.lon;

                    let distance = Infinity;

                    if (rawLat?.trim() && rawLon?.trim()) {

                        const bankLat = Number(rawLat);

                        const bankLon = Number(rawLon);

                        if (
                            Number.isFinite(bankLat)
                            &&
                            Number.isFinite(bankLon)
                            &&
                            bankLat >= -90
                            &&
                            bankLat <= 90
                            &&
                            bankLon >= -180
                            &&
                            bankLon <= 180
                        ) {

                            distance = calculateDistance(
                                userLat,
                                userLon,
                                bankLat,
                                bankLon
                            );
                        }
                    }

                    return {
                        row,
                        distance
                    };
                });


                // Check available coordinates

                const hasValidLocation = bankDistances.some(
                    bank => Number.isFinite(bank.distance)
                );

                if (!hasValidLocation) {

                    alert(
                        'Location coordinates are not available '
                        + 'for these blood banks.'
                    );

                    return;
                }


                // Nearest blood banks first

                bankDistances.sort((a, b) => {

                    if (a.distance === b.distance) return 0;

                    return a.distance < b.distance ? -1 : 1;
                });


                // Update table order and distance badges

                bankDistances.forEach(({ row, distance }) => {

                    const oldBadge = row.querySelector(
                        '.distance-badge'
                    );

                    if (oldBadge) {

                        oldBadge.remove();
                    }

                    const bankNameCell = row.cells[1];

                    if (bankNameCell) {

                        const badge = document.createElement('span');

                        badge.className = 'distance-badge';

                        badge.textContent = Number.isFinite(distance)
                            ? `${distance.toFixed(2)} km away`
                            : 'Location unavailable';

                        bankNameCell.appendChild(badge);
                    }

                    tbody.appendChild(row);
                });

            } catch (error) {

                console.error('Nearby sorting failed:', error);

                alert('Unable to sort nearby blood banks.');

            } finally {

                resetButton();
            }
        },

        (error) => {

            const errorMessages = {

                1: 'Location permission denied.',

                2: 'Your location is currently unavailable.',

                3: 'Location request timed out.'
            };

            alert(
                errorMessages[error.code]
                || 'Unable to get your location.'
            );

            resetButton();
        },

        {
            enableHighAccuracy: true,
            timeout: 20000,
            maximumAge: 0
        }
    );
});
