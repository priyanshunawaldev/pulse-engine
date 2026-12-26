import { useQuery } from "@tanstack/react-query";
import { fetchHealthSnapshot } from "../lib/api";

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: fetchHealthSnapshot,
    refetchInterval: 15_000,
    staleTime: 10_000,
    retry: false,
  });
}
