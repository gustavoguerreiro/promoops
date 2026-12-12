import { useQuery } from "@tanstack/react-query"

import { api } from "@/lib/api"
import type { Me } from "@/lib/types"

/** The signed-in person: username, granted scopes and the pages those scopes open. */
export function useMe(enabled = true) {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/api/v1/me"), staleTime: 5 * 60_000, enabled })
}
