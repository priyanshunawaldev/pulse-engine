import { ClerkProvider } from "@clerk/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./index.css";
import { warmPaperClerkAppearance } from "./lib/clerkTheme";

const publishableKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY?.trim() || "";
const clerkConfigured = publishableKey.length > 0;

const queryClient = new QueryClient({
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

const rootEl = document.getElementById("root")!;

createRoot(rootEl).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      {clerkConfigured ? (
        <ClerkProvider publishableKey={publishableKey} appearance={warmPaperClerkAppearance}>
          <App clerkConfigured />
        </ClerkProvider>
      ) : (
        <App clerkConfigured={false} />
      )}
    </QueryClientProvider>
  </StrictMode>,
);
