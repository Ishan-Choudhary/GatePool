// Live SAM Stack API Configuration
export const API_URL = "https://atolra9nm3.execute-api.ap-south-1.amazonaws.com";

export async function apiCall(endpoint, options = {}) {
  const token = localStorage.getItem('gatepool_token');
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
    ...(options.headers || {})
  };

  const res = await fetch(`${API_URL}${endpoint}`, {
    ...options,
    headers
  });

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || data.message || `API Error: ${res.status}`);
  }
  return data;
}
