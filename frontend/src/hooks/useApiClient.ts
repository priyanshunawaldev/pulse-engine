import { useAuth } from "@clerk/react";
import { useMemo } from "react";
import { createApiClient, type PulseApiClient } from "../lib/api";

export function useApiClient(): PulseApiClient {
  const { getToken } = useAuth();
  return useMemo(() => createApiClient(() => getToken()), [getToken]);
}
