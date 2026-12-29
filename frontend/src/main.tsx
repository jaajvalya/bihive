import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";

import { App } from "./App";
import { ApiError } from "./lib/api";
import "./styles.css";
import { Toasts } from "./ui/ui";

const client = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false, staleTime: 10_000,
      retry: (count, error) => count < 1 && error instanceof ApiError && (error.status === 0 || error.status === 503),
    },
  },
});

// The router keeps the whole app in one route, so screens can ask before unsaved work is lost.
const router = createBrowserRouter([{ path: "*", element: <Toasts><App /></Toasts> }]);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
