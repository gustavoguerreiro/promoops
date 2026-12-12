import { Component, type ReactNode } from "react"
import { useLocation } from "react-router-dom"

import { ErrorState } from "@/components/app/states"

class Boundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (this.state.error) {
      return <ErrorState error={new Error("This page failed to render. Other pages still work.")} onRetry={() => this.setState({ error: null })} />
    }
    return this.props.children
  }
}

/** Keeps a rendering failure inside one page; navigating elsewhere resets it. */
export function PageBoundary({ children }: { children: ReactNode }) {
  const { pathname } = useLocation()
  return <Boundary key={pathname}>{children}</Boundary>
}
