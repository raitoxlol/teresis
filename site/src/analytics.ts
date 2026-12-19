import {inject} from '@vercel/analytics';
import {injectSpeedInsights} from '@vercel/speed-insights';

// www.raitox.tech proxies /teresis/* to this project, so the default /_vercel/* paths would reach
// the parent site's project. Route the scripts and their beacons through the /teresis prefix instead.
const basePath = `${import.meta.env.BASE_URL}_vercel`;

// A local static build has no Vercel endpoints. Keep development visits out of analytics.
const localPreview = location.hostname === 'localhost' || /^[\d.]+$|^\[/.test(location.hostname);
if (!localPreview) {
  inject({basePath});
  injectSpeedInsights({basePath});
}
