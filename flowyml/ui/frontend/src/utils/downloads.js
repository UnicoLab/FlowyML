import { getBaseUrl } from './api';
import { assetApiPath } from './runPath';

export const downloadArtifactById = async (artifactId, project) => {
    if (!artifactId) {
        return;
    }

    const baseUrl = await getBaseUrl();
    const url = baseUrl + assetApiPath(artifactId, project, '/download');
    window.open(url, '_blank', 'noopener,noreferrer');
};
