const campusHour = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/Chicago",
  hour: "numeric",
  hourCycle: "h23",
});

export default {
  async scheduled(controller, env) {
    // Both UTC offsets are scheduled. Only dispatch at 4:00 a.m. Central.
    if (campusHour.format(controller.scheduledTime) !== "04") {
      return;
    }

    if (!env.GITHUB_DISPATCH_TOKEN) {
      throw new Error("GITHUB_DISPATCH_TOKEN is missing");
    }

    const response = await fetch(
      "https://api.github.com/repos/plon/illinispots/actions/workflows/tableau-daily-events.yml/dispatches",
      {
        method: "POST",
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
          "Content-Type": "application/json",
          "User-Agent": "illinispots-tableau-scheduler",
        },
        body: JSON.stringify({ ref: "main" }),
        redirect: "error",
      },
    );

    if (!response.ok) {
      throw new Error(`GitHub workflow dispatch failed (HTTP ${response.status})`);
    }

    console.log("GitHub accepted the Tableau workflow dispatch");
  },
};
