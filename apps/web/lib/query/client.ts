import { QueryClient, defaultShouldDehydrateQuery } from '@tanstack/react-query';

export function buildQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        gcTime: 5 * 60_000,
        refetchOnWindowFocus: false,
        retry: (failure, error) => {
          if (error instanceof Error && /4\d\d/.test(error.message)) return false;
          return failure < 2;
        },
      },
      dehydrate: {
        shouldDehydrateQuery: (query) =>
          defaultShouldDehydrateQuery(query) || query.state.status === 'pending',
      },
    },
  });
}
