import { describe, expect, it } from "vitest";
import { routeFormErrors } from "@/lib/route-fields";

describe("route form errors", () => {
  it("puts the API's nested origin/destination errors on the form's fields", () => {
    expect(
      routeFormErrors({
        "origin.radius_m": "يجب ألا تقل القيمة عن 20",
        "destination.latitude": "أدخل رقمًا",
        "destination.longitude": "أدخل رقمًا",
        "origin.name": "هذا الحقل مطلوب",
        "intermediate_stops.0.latitude": "أدخل رقمًا",
        name: "هذا الحقل مطلوب",
      }),
    ).toEqual({
      origin_radius: "يجب ألا تقل القيمة عن 20",
      destination_lat: "أدخل رقمًا",
      destination_lng: "أدخل رقمًا",
      origin_name: "هذا الحقل مطلوب",
      "intermediate_stops.0.latitude": "أدخل رقمًا",
      name: "هذا الحقل مطلوب",
    });
  });

  it("leaves a missing error map alone", () => {
    expect(routeFormErrors(undefined)).toBeUndefined();
  });
});
