import { Routes, Route } from 'react-router-dom'
import Layout from './components/Layout'
import ChatPage from './pages/ChatPage'
import EquipmentPage from './pages/EquipmentPage'
import KnowledgeGraphPage from './pages/KnowledgeGraphPage'
import WorkordersPage from './pages/WorkordersPage'
import TrendsPage from './pages/TrendsPage'
import IncidentsPage from './pages/IncidentsPage'

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<ChatPage />} />
        <Route path="/chat" element={<ChatPage />} />
        <Route path="/equipment" element={<EquipmentPage />} />
        <Route path="/knowledge-graph" element={<KnowledgeGraphPage />} />
        <Route path="/workorders" element={<WorkordersPage />} />
        <Route path="/trends" element={<TrendsPage />} />
        <Route path="/incidents" element={<IncidentsPage />} />
      </Route>
    </Routes>
  )
}
