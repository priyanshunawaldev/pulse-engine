import { ClerkProvider, useAuth } from "@clerk/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode, useMemo, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./index.css";
import { warmPaperClerkAppearance } from "./lib/clerkTheme";

const publishableKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY?.trim() || "";
const clerkConfigured = publishableKey.length > 0;

function makeQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        retry: 1,
      },
      mutations: {
        retry: false,
      },
    },
  });
}

/**
 * Bind each QueryClient cache instance to the active Clerk userId so switching
 * identities without a full page reload never flashes or retains the prior
 * tenant's cached accounts, transactions, or webhooks.
 */
function TenantQueryProvider({ children }: { children: ReactNode }) {
  const { userId } = useAuth();
  const cacheKey = userId ?? "__anonymous__";
  const queryClient = useMemo(() => makeQueryClient(), [cacheKey]);
  return (
    <QueryClientProvider key={cacheKey} client={queryClient}>
      {children}
    </QueryClientProvider>
  );
}

const unauthenticatedClient = makeQueryClient();
const rootEl = document.getElementById("root")!;

createRoot(rootEl).render(
  <StrictMode>
    {clerkConfigured ? (
      <ClerkProvider publishableKey={publishableKey} appearance={warmPaperClerkAppearance}>
        <TenantQueryProvider>
          <App clerkConfigured />
        </TenantQueryProvider>
      </ClerkProvider>
    ) : (
      <QueryClientProvider client={unauthenticatedClient}>
        <App clerkConfigured={false} />
      </QueryClientProvider>
    )}
  </StrictMode>,
);
