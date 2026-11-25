export const libraryPageSize = 10

export function libraryPageCount(total: number): number {
  return Math.max(1, Math.ceil(total / libraryPageSize))
}

export function libraryPageOffset(page: number): number {
  return (page - 1) * libraryPageSize
}

export function parseLibraryPage(input: string, lastPage: number): number | undefined {
  if (!/^[0-9]+$/.test(input)) return
  const page = Number(input)
  return page >= 1 && page <= lastPage ? page : undefined
}
