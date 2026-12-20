
document.addEventListener("DOMContentLoaded", () => {

    const dataElement = document.getElementById(
        "admin-analytics-data"
    );

    if (!dataElement) {
        return;
    }

    // Chart.js loading failure

    if (typeof Chart === "undefined") {

        document.querySelectorAll(".analytics-chart")
            .forEach((container) => {

                container.textContent =
                    "Chart unavailable. Please refer to the report values.";

            });

        return;
    }

    const data = JSON.parse(dataElement.textContent);

    const colors = [
        "#be123c",
        "#2563eb",
        "#16a34a",
        "#d97706",
        "#64748b",
        "#7c3aed"
    ];

    Chart.defaults.font.family =
        "system-ui, -apple-system, sans-serif";

    Chart.defaults.color = "#475569";


    // 1. Empty chart handling

    function showEmptyChart(
        canvas,
        title = "No records available",
        description = "Data will appear here when records become available."
    ) {

        const container = document.createElement("div");

        container.className = "analytics-empty-state";

        const icon = document.createElement("div");

        icon.className = "analytics-empty-icon";

        icon.setAttribute("aria-hidden", "true");

        icon.textContent = "\u25A5";

        const heading = document.createElement("strong");

        heading.textContent = title;

        const message = document.createElement("p");

        message.textContent = description;

        container.append(icon, heading, message);

        canvas.parentElement.replaceChildren(container);

    }


    // 2. Reusable doughnut chart

    function createDoughnut(id, dataset) {

        const canvas = document.getElementById(id);

        if (!canvas || !dataset) {
            return;
        }

        const total = dataset.data.reduce(
            (sum, value) => sum + value,
            0
        );

        if (total === 0) {

            showEmptyChart(canvas);

            return;
        }

        new Chart(canvas, {

            type: "doughnut",

            data: {

                labels: dataset.labels,

                datasets: [{
                    data: dataset.data,
                    backgroundColor: colors,
                    borderColor: "#ffffff",
                    borderWidth: 3,
                    hoverOffset: 5
                }]
            },

            options: {

                responsive: true,

                maintainAspectRatio: false,

                cutout: "65%",

                plugins: {

                    legend: {

                        position: "bottom",

                        labels: {

                            usePointStyle: true,

                            padding: 15
                        }
                    }
                }
            }
        });
    }


    // 3. Blood inventory stacked bar chart

    

    const inventoryCanvas = document.getElementById(
        "inventoryChart"
    );

    if (inventoryCanvas && data.inventory) {

        const inventoryTotal = data.inventory.datasets.reduce(
            (total, dataset) => {

                return total + dataset.data.reduce(
                    (sum, value) => sum + Number(value),
                    0
                );

            },
            0
        );

        if (inventoryTotal === 0) {

            showEmptyChart(
                inventoryCanvas,
                "No available blood inventory",
                "There are currently no available blood units across active and approved blood banks."
            );

        } else {

            new Chart(inventoryCanvas, {

                type: "bar",

                data: {

                    labels: data.inventory.labels,

                    datasets: data.inventory.datasets.map(
                        (dataset, index) => ({

                            ...dataset,

                            backgroundColor: colors[index],

                            borderRadius: 4,

                            maxBarThickness: 55

                        })
                    )

                },

                options: {

                    responsive: true,

                    maintainAspectRatio: false,

                    scales: {

                        x: {
                            stacked: true
                        },

                        y: {

                            stacked: true,

                            beginAtZero: true,

                            ticks: {
                                precision: 0
                            },

                            title: {
                                display: true,
                                text: "Available Units"
                            }

                        }

                    },

                    plugins: {

                        legend: {
                            position: "bottom"
                        }

                    }

                }

            });

        }

    }


    // 4. Monthly activity line chart

    const monthlyCanvas = document.getElementById(
        "monthlyChart"
    );

    if (monthlyCanvas) {

        new Chart(monthlyCanvas, {

            type: "line",

            data: {

                labels: data.monthly.labels,

                datasets: [

                    {
                        label: "Verified Donations",

                        data: data.monthly.donations,

                        borderColor: "#16a34a",

                        backgroundColor: "rgba(22,163,74,0.08)",

                        tension: 0.3,

                        fill: true,

                        pointRadius: 4
                    },

                    {
                        label: "Emergency Requests",

                        data: data.monthly.emergencies,

                        borderColor: "#be123c",

                        backgroundColor: "rgba(190,18,60,0.08)",

                        tension: 0.3,

                        fill: true,

                        pointRadius: 4
                    }
                ]
            },

            options: {

                responsive: true,

                maintainAspectRatio: false,

                scales: {

                    y: {

                        beginAtZero: true,

                        ticks: {
                            precision: 0
                        }
                    }
                },

                plugins: {

                    legend: {
                        position: "bottom"
                    }
                }
            }
        });
    }


    // 5. Status distribution charts

    createDoughnut(
        "donationChart",
        data.donations
    );

    createDoughnut(
        "emergencyChart",
        data.emergencies
    );

    createDoughnut(
        "savingsChart",
        data.savings
    );

    createDoughnut(
        "redemptionChart",
        data.redemptions
    );

    createDoughnut(
        "exchangeChart",
        data.exchanges
    );

});
