// Dashboard settings. Any of them can be overridden in the URL, e.g.
//   http://localhost:8080/?theme=dark&follow=chiller_2&pollMs=500
window.ARGO_DASH = {
  api: "", // base URL of the API; empty = the server that served this page (python -m argonauts_aas dashboard)
  theme: "light", // "light" (projector) or "dark"; same colour semantics
  follow: "", // pin the bottom strip to one machine id; empty = follow the machine that is off-nominal
  fallback: "heater_1", // the bottom strip shows this one while everything is nominal
  pollMs: 1000, // telemetry polling period
  rules: {
    devC: 10, // |T - T_out_C| above this: "off setpoint" (caution)
    overload: 1.0, // Power_W above P_nom_W * overload: "overload" (warning)
    staleS: 5, // no telemetry for this long: "silent"
  },
  historyS: 900, // history kept per series: 15 min
  windowS: 300, // seconds shown on the plots
  timelineLines: 12, // lines shown in "Événements"
};
