import "server-only";
import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { env } from "./env";
import { forwardingHeaders } from "./forwarding";
import { getSessionToken } from "./session";

export type ApiErrorBody = {
  code: string;
  message: string;
  details?: {
    fields?: { loc: string[]; msg: string; type: string }[];
    [key: string]: unknown;
  };
};

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly body: ApiErrorBody,
  ) {
    super(body.message);
    this.name = "ApiError";
  }

  get code(): string {
    return this.body.code;
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

type RequestOptions = {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  query?: Query;
  /** Skip the session token (login). */
  anonymous?: boolean;
  /** Return null on 404 instead of throwing. */
  allow404?: boolean;
};

function buildUrl(path: string, query?: Query): string {
  const url = new URL(`${env.apiUrl}/api/v1${path}`);
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== "")
      url.searchParams.set(key, String(value));
  }
  return url.toString();
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  // Correlates this call with the API's log line; shown to the user on server errors.
  const requestId = crypto.randomUUID().replaceAll("-", "");
  const headers: Record<string, string> = {
    ...(await clientDetails()),
    Accept: "application/json",
    "X-Request-ID": requestId,
  };
  if (!options.anonymous) {
    const token = await getSessionToken();
    if (!token) redirect("/login");
    headers.Authorization = `Bearer ${token}`;
  }
  const isForm = options.body instanceof FormData;
  if (options.body !== undefined && !isForm) headers["Content-Type"] = "application/json";

  let res: Response;
  try {
    res = await fetch(buildUrl(path, options.query), {
      method: options.method ?? "GET",
      headers,
      body:
        options.body === undefined
          ? undefined
          : isForm
            ? (options.body as FormData)
            : JSON.stringify(options.body),
      cache: "no-store",
    });
  } catch {
    throw new ApiError(503, {
      code: "api_unreachable",
      message: "تعذر الاتصال بالخادم، حاول مرة أخرى",
    });
  }

  if (res.status === 401 && !options.anonymous) {
    // Session ended (expired, revoked, account disabled): clear the cookie and re-login.
    redirect("/auth/clear");
  }
  if (res.status === 404 && options.allow404) return null as T;

  const text = await res.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    // e.g. an HTML 502 page from a proxy; treated as an error without a body.
    if (res.ok)
      throw new ApiError(502, { code: "bad_response", message: "رد غير متوقع من الخادم" });
  }
  if (
    res.status === 403 &&
    (data as { error?: ApiErrorBody } | null)?.error?.code === "twofa_setup_required"
  ) {
    // U31: two-factor login must be turned on first (account page stays available).
    redirect("/account");
  }
  if (
    res.status === 403 &&
    (data as { error?: ApiErrorBody } | null)?.error?.code === "reauth_required"
  ) {
    // U35: a sensitive action needs a recent password (and 2FA) confirmation.
    redirect(`/confirm?next=${encodeURIComponent(await returnPath())}`);
  }
  if (!res.ok) {
    const body = (data as { error?: ApiErrorBody } | null)?.error ?? {
      code: "http_error",
      message: "حدث خطأ غير متوقع",
    };
    if (res.status >= 500) {
      body.message = `${body.message} (رمز المتابعة: ${requestId.slice(0, 12)})`;
    }
    throw new ApiError(res.status, body);
  }
  return data as T;
}

export const api = {
  get: <T>(path: string, query?: Query, opts?: Omit<RequestOptions, "method" | "query">) =>
    request<T>(path, { ...opts, query }),
  post: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, "method" | "body">) =>
    request<T>(path, { ...opts, method: "POST", body: body ?? {} }),
  patch: <T>(path: string, body: unknown) => request<T>(path, { method: "PATCH", body }),
  put: <T>(path: string, body: unknown) => request<T>(path, { method: "PUT", body }),
  delete: <T>(path: string) => request<T>(path, { method: "DELETE" }),
  /** Multipart upload (the browser's file is forwarded as is). */
  upload: <T>(path: string, form: FormData) => request<T>(path, { method: "POST", body: form }),
};

/** The office user's signed address and user agent, for the API's throttles and audit log. */
async function clientDetails(): Promise<Record<string, string>> {
  try {
    return forwardingHeaders(await headers(), {
      secret: env.bffSharedSecret,
      hops: env.trustedProxyHops,
      now: Math.floor(Date.now() / 1000),
    });
  } catch {
    // Outside a request (should not happen): send nothing extra.
    return {};
  }
}

/** Same-site path of the page the user was on (for returning after a confirmation). */
async function returnPath(): Promise<string> {
  try {
    const referer = (await headers()).get("referer");
    if (referer) {
      const url = new URL(referer);
      if (url.pathname.startsWith("/") && !url.pathname.startsWith("//")) {
        return `${url.pathname}${url.search}`;
      }
    }
  } catch {
    // Outside a request (should not happen): fall back to the dashboard.
  }
  return "/";
}
