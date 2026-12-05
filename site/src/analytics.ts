import {inject} from '@vercel/analytics';
import {injectSpeedInsights} from '@vercel/speed-insights';

// www.raitox.tech proxies /teresis/* to this project, so the default /_vercel/* paths would reach
// the parent site's project. Route the scripts and their beacons through the /teresis prefix instead.
const basePath = `${import.meta.env.BASE_URL}_vercel`;

inject({basePath});
injectSpeedInsights({basePath});
