
document.addEventListener("DOMContentLoaded", () => {

    const dataElement = document.getElementById(
        "admin-analytics-data"
    );

    if (!dataElement) {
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


    // Keep the real zero values in the legend and render a neutral ring.
    const emptyRing = {
        id: "emptyRing",
        afterDraw(chart) {
            if (!chart.data.datasets[0].data.every(value => Number(value) === 0)) return;
            const {ctx, chartArea: {left, top, width, height}} = chart;
            const radius = Math.min(width, height) / 2;
            ctx.save();
            ctx.translate(left + width / 2, top + height / 2);
            ctx.strokeStyle = "#e2e8f0";
            ctx.lineWidth = radius * 0.32;
            ctx.beginPath();
            ctx.arc(0, 0, radius * 0.8, 0, Math.PI * 2);
            ctx.stroke();
            ctx.fillStyle = "#475569";
            ctx.font = "600 20px system-ui";
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText("0", 0, 0);
            ctx.restore();
        }
    };

    // 2. Reusable doughnut chart

    function createDoughnut(id, dataset) {

        const canvas = document.getElementById(id);

        if (!canvas || !dataset) {
            return;
        }

        new Chart(canvas, {

            type: "doughnut",
            plugins: [emptyRing],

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
                        suggestedMax: 1,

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
                        suggestedMax: 1,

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
