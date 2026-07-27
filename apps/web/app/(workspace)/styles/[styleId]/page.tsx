import { StyleDetailView } from '../../../../features/styles/StyleDetailView';

export default function StyleDetailPage({ params }: { params: { styleId: string } }) {
  return <StyleDetailView styleId={params.styleId} />;
}
