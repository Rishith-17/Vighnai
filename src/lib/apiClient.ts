import { supabase } from "./supabase";

async function authenticatedHeaders(headersInit?: HeadersInit): Promise<HeadersInit | undefined> {
  // Preserve the caller's exact header shape when auth is not configured. This
  // keeps local development and transport tests independent from Supabase.
  if (!supabase) return headersInit;

  const headers = new Headers(headersInit);
  if (headers.has("Authorization")) return headers;

  const { data, error } = await supabase.auth.getSession();
  if (error) throw new Error("Unable to read the authentication session.");
  if (!data.session?.access_token) throw new Error("Sign in is required.");
  headers.set("Authorization", `Bearer ${data.session.access_token}`);
  return headers;
}

export async function apiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const headers = await authenticatedHeaders(init.headers);
  const response = await fetch(input, { ...init, headers });
  if (response.status !== 401 || !supabase) return response;

  const { data, error } = await supabase.auth.refreshSession();
  if (error || !data.session?.access_token) return response;

  const retryHeaders = new Headers(init.headers);
  retryHeaders.set("Authorization", `Bearer ${data.session.access_token}`);
  return fetch(input, { ...init, headers: retryHeaders });
}
