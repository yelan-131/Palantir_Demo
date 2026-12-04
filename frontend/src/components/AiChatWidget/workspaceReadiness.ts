import { createContext, useContext, useEffect, type Dispatch, type SetStateAction } from 'react';
import { useLocation, type Location } from 'react-router-dom';
import type { WorkspaceReadiness } from './pageControls';

export type LocationReadiness = WorkspaceReadiness & { locationKey: string };

export const WorkspaceReadinessContext = createContext<Dispatch<SetStateAction<LocationReadiness | undefined>> | undefined>(undefined);

function workspaceNavigation(location: Location): LocationReadiness | undefined {
  const navigationId = location.state?.aiNavigationId;
  if (typeof navigationId !== 'string' || !navigationId) return;
  return { navigationId, locationKey: location.key, route: location.pathname + location.search + location.hash };
}

export function getWorkspaceReadiness(location: Location, reported?: LocationReadiness, applicationHomeReady = false) {
  const navigation = workspaceNavigation(location);
  if (!navigation) return;
  if (applicationHomeReady) return navigation;
  if (reported?.locationKey === navigation.locationKey && reported.navigationId === navigation.navigationId && reported.route === navigation.route) {
    return reported;
  }
}

export function useReportWorkspaceReadiness(ready: boolean, componentPage?: WorkspaceReadiness['component_page']) {
  const navigation = workspaceNavigation(useLocation());
  const publish = useContext(WorkspaceReadinessContext);
  const navigationId = navigation?.navigationId;
  const locationKey = navigation?.locationKey;
  const route = navigation?.route;
  const code = componentPage?.code;
  const title = componentPage?.title;
  useEffect(() => {
    if (!ready || !publish || !navigationId || !locationKey || !route) return;
    const readiness = { navigationId, locationKey, route, ...(code && title && { component_page: { code, title } }) };
    publish(readiness);
    return () => publish(current => current === readiness ? undefined : current);
  }, [ready, publish, navigationId, locationKey, route, code, title]);
}
