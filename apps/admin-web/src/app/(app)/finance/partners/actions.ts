"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { api } from "@/lib/api";
import { boundId } from "@/lib/bound";
import { errorToFormState, formValues } from "@/lib/form-state";
import type { FormState } from "@/lib/forms";
import { textOrNull } from "@/lib/parse";
import { versionBody } from "@/lib/partners";

const PAGE = "/finance/partners";
const VERSIONS = "/finance/partners/versions";

export async function createPartnerAction(_: FormState, formData: FormData): Promise<FormState> {
  try {
    await api.post("/partners", {
      name: textOrNull(formData, "name"),
      notes: textOrNull(formData, "notes"),
    });
  } catch (error) {
    return errorToFormState(error, formValues(formData));
  }
  revalidatePath(PAGE);
  revalidatePath(VERSIONS);
  redirect(`${VERSIONS}?notice=created`);
}

export async function togglePartnerAction(
  id: string,
  active: boolean,
  _state: FormState,
  _formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  try {
    await api.patch(`/partners/${id}`, { is_active: active === true });
  } catch (error) {
    return errorToFormState(error);
  }
  revalidatePath(VERSIONS);
  redirect(`${VERSIONS}?notice=record_updated`);
}

export async function createVersionAction(
  partnerIds: string[],
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  const ids = partnerIds.map((id) => boundId(id));
  try {
    await api.post("/partners/ownership-versions", versionBody(formData, ids));
  } catch (error) {
    return errorToFormState(error, formValues(formData));
  }
  revalidatePath(PAGE);
  revalidatePath(VERSIONS);
  redirect(`${VERSIONS}?notice=created`);
}

export async function voidVersionAction(
  id: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  try {
    await api.post(`/partners/ownership-versions/${id}/void`, {
      reason: textOrNull(formData, "reason"),
    });
  } catch (error) {
    return errorToFormState(error, formValues(formData));
  }
  revalidatePath(PAGE);
  revalidatePath(VERSIONS);
  redirect(`${VERSIONS}?notice=record_void`);
}
