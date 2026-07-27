import { MaterialDetailView } from '../../../../features/knowledge/MaterialDetailView';

interface MaterialDetailPageProps {
  params: { materialId: string };
}

export default function MaterialDetailPage({ params }: MaterialDetailPageProps) {
  return <MaterialDetailView materialId={params.materialId} />;
}
