/** API stop field -> suffix of the route form's input name (`origin_lat`, …). */
const STOP_FIELD: Record<string, string> = {
  name: "name",
  latitude: "lat",
  longitude: "lng",
  radius_m: "radius",
};

/**
 * The API reports origin/destination errors as `origin.radius_m`; the route form's
 * inputs are named `origin_radius`. Without this the message has no field to show
 * next to, and the user sees only the generic «البيانات المدخلة غير صحيحة».
 * Intermediate-stop errors keep their key: the stops list shows them itself.
 */
export function routeFormErrors(
  errors: Record<string, string> | undefined,
): Record<string, string> | undefined {
  if (!errors) return errors;
  const out: Record<string, string> = {};
  for (const [key, msg] of Object.entries(errors)) {
    const m = /^(origin|destination)\.(\w+)$/.exec(key);
    const suffix = m ? STOP_FIELD[m[2]!] : undefined;
    out[m && suffix ? `${m[1]}_${suffix}` : key] = msg;
  }
  return out;
}
