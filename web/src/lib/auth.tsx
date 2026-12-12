import { User, UserManager, WebStorageStateStore } from "oidc-client-ts"
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { useNavigate } from "react-router-dom"

export const config = {
  apiUrl: import.meta.env.VITE_API_URL ?? "http://localhost:8000",
  authority: import.meta.env.VITE_OIDC_AUTHORITY ?? "http://localhost:8180/realms/promoops",
  clientId: import.meta.env.VITE_OIDC_CLIENT_ID ?? "promoops-web",
}

// Every page scope is requested; Keycloak grants only those the user's role maps to (role-gated scopes).
const SCOPES = "openid agent:run inventory:read orders:read logistics:read orders:approve audit:read"

export const userManager = new UserManager({
  authority: config.authority,
  client_id: config.clientId,
  redirect_uri: `${window.location.origin}/callback`,
  post_logout_redirect_uri: `${window.location.origin}/`,
  response_type: "code", // authorization code + PKCE (public client, no secret in the browser)
  scope: SCOPES,
  // Session storage: tokens do not outlive the tab and are not shared across tabs.
  userStore: new WebStorageStateStore({ store: window.sessionStorage }),
  automaticSilentRenew: true,
  // Logout revokes the refresh and access tokens at Keycloak, not just the local copies (review R5-08).
  revokeTokensOnSignout: true,
})

// The authorization code can be redeemed once: share one exchange even if React mounts twice (StrictMode).
let signInPromise: Promise<User> | null = null
const completeSignIn = () => (signInPromise ??= userManager.signinRedirectCallback())

type AuthState =
  | { status: "loading" }
  | { status: "anonymous"; error?: string }
  | { status: "authenticated"; user: User }

const AuthContext = createContext<{
  state: AuthState
  signIn: () => Promise<void>
  signOut: () => Promise<void>
}>({ state: { status: "loading" }, signIn: async () => {}, signOut: async () => {} })

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" })
  // A ref: the auth effect must run once, not again on every navigation.
  const navigate = useRef(useNavigate())

  useEffect(() => {
    let cancelled = false
    const done = (next: AuthState) => {
      if (!cancelled) setState(next)
    }
    async function init() {
      try {
        if (window.location.pathname === "/callback") {
          const user = await completeSignIn()
          // Only a same-origin path: never "//host" or "/\\host", which browsers read as another origin.
          const target = typeof user.state === "string" && /^\/(?![/\\])/.test(user.state) ? user.state : "/"
          // Through the router, so the app renders the page the user started from (not /callback).
          navigate.current(target, { replace: true })
          done({ status: "authenticated", user })
          return
        }
        const user = await userManager.getUser()
        if (user && !user.expired) done({ status: "authenticated", user })
        else done({ status: "anonymous" })
      } catch (err) {
        done({ status: "anonymous", error: err instanceof Error ? err.message : "Sign-in failed." })
      }
    }
    void init()
    const onLoaded = (user: User) => done({ status: "authenticated", user })
    const onEnded = () => done({ status: "anonymous", error: "Your session ended. Sign in again." })
    userManager.events.addUserLoaded(onLoaded)
    userManager.events.addSilentRenewError(onEnded)
    userManager.events.addUserSignedOut(onEnded)
    return () => {
      cancelled = true
      userManager.events.removeUserLoaded(onLoaded)
      userManager.events.removeSilentRenewError(onEnded)
      userManager.events.removeUserSignedOut(onEnded)
    }
  }, [])

  const value = useMemo(
    () => ({
      state,
      signIn: () => userManager.signinRedirect({ state: window.location.pathname + window.location.search }),
      // signoutRedirect sends the id_token_hint (so Keycloak ends the SSO session without a prompt), revokes
      // the tokens and then removes the stored user. Removing the user first would drop the hint (R5-08).
      signOut: () => userManager.signoutRedirect(),
    }),
    [state],
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export const useAuth = () => useContext(AuthContext)
